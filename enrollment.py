"""Create an OPDUnlock v1 PIN slot and protect transient Data pages on Windows.

Matches OPDUnlockCore.h, using OpenSSL EVP. No password or PIN goes through
the shell, environment, command line or machine-readable job settings.
"""
import ctypes as c
import hashlib
import json
import os
from pathlib import Path
import re
import struct
import uuid

from hardware_profile import _adt_child, _parse_adt_node
from layout import BLOCK, require
from tablet import validate_name

CRYPTO = Path(__file__).resolve().parent/'tools/openssl/libcrypto-3-x64.dll'
LIB_SHA = 'f8839fd7d5b5e7b1763c88705538c5762a2f97df17f37092e37de3c663f30b1e'
ITERATIONS = 150000
JOB_FILE = 'enrollment.dpapi'


def validate_login(username, password, pin, enabled):
    validate_name(username)
    require(isinstance(password,str) and len(password) >= 10 and len(password.encode()) <= 255
            and not any(ord(char) < 32 or ord(char) == 127 for char in password),
            '系统密码至少 10 个字符，不含控制字符，UTF-8 最长 255 字节')
    require(type(enabled) is bool, '请确认是否启用触控 PIN')
    if enabled:
        require(isinstance(pin,str) and re.fullmatch(r'[0-9]{4,8}',pin), '请设置 4–8 位数字 PIN')
    else:
        require(pin is None, '关闭触控 PIN 后不应传入 PIN')


def platform_uuid(adt):
    # XNU IOPlatformExpertDevice::generatePlatformUUID on arm64.
    props = _adt_child(_parse_adt_node(adt)[0],'chosen')['props']
    def value(key, length):
        start, size = props[key]
        require(size == length,'无法确定 OPD 平台标识')
        return adt[start:start+size]
    namespace = bytes.fromhex('a6dd4ccbb5e84af5acddb6dc6a0542b8')
    digest = hashlib.sha1(namespace+value('unique-chip-id',8)+value('chip-id',4)).digest()
    return str(uuid.UUID(bytes=digest[:16],version=5)).upper()


def encrypt(key, iv, aad, plaintext):
    require(len(key)==32 and len(iv)==12 and 0 < len(plaintext)<=255,'OPD 加密参数错误')
    if os.name != 'nt':
        # The Mac interoperability suite can also be run with the cryptography wheel.
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        wrapped = AESGCM(key).encrypt(iv,plaintext,aad)
        return wrapped[:-16],wrapped[-16:]
    require(hashlib.sha256(CRYPTO.read_bytes()).hexdigest()==LIB_SHA, 'OpenSSL 组件不匹配')
    lib = c.CDLL(str(CRYPTO))
    ptr, integer = c.c_void_p, c.c_int
    def func(name, result, *args):
        fn = getattr(lib,'EVP_'+name)
        fn.restype, fn.argtypes = result, args
        return fn
    allocate = func('CIPHER_CTX_new',ptr)
    release = func('CIPHER_CTX_free',None,ptr)
    cipher = func('aes_256_gcm',ptr)
    init = func('EncryptInit_ex',integer,ptr,ptr,ptr,ptr,ptr)
    update = func('EncryptUpdate',integer,ptr,ptr,c.POINTER(integer),ptr,integer)
    final = func('EncryptFinal_ex',integer,ptr,ptr,c.POINTER(integer))
    control = func('CIPHER_CTX_ctrl',integer,ptr,integer,integer,ptr)
    ctx = allocate()
    require(ctx, '无法初始化 OpenSSL')
    try:
        count = integer()
        buf = c.create_string_buffer(len(plaintext)+16)
        tag = c.create_string_buffer(16)
        require(init(ctx,cipher(),None,key,iv)==1 and
                update(ctx,None,c.byref(count),aad,len(aad))==1 and
                update(ctx,buf,c.byref(count),plaintext,len(plaintext))==1 and
                count.value==len(plaintext) and
                final(ctx,c.byref(buf,count.value),c.byref(count))==1 and count.value==0 and
                control(ctx,0x10,16,tag)==1, '生成 OPD 凭据失败')  # EVP_CTRL_AEAD_GET_TAG
        return buf.raw[:len(plaintext)],tag.raw
    finally:
        release(ctx)


def envelope(adt, username, password, pin):
    validate_login(username,password,pin,True)
    platform = platform_uuid(adt)
    salt, iv = os.urandom(16), os.urandom(12)
    key = hashlib.pbkdf2_hmac('sha256',pin.encode('ascii'),salt,ITERATIONS,32)
    aad = f'{username}|{platform}|v1|pin'.encode()
    encrypted, tag = encrypt(key,iv,aad,password.encode())
    doc = dict(version=1, username=username, platform=platform, defaultMode='pin', handedness='center',
               hidePattern=False, patternSlot=dict(enabled=False),
               pinSlot=dict(enabled=True, iterations=ITERATIONS, pinLength=len(pin),
                            salt=salt.hex(), iv=iv.hex(), ciphertext=encrypted.hex(), tag=tag.hex()))
    data = json.dumps(doc,sort_keys=True).encode('ascii')
    require(len(data) < BLOCK, 'OPD 配置超出单页')
    return data.ljust(BLOCK,b' ')


def _dpapi(data, entropy, *, restore=False):
    require(os.name == 'nt', '首次安装及续传需要 Windows 账户的数据保护服务')
    class Blob(c.Structure):
        _fields_ = [('size',c.c_uint32),('data',c.c_void_p)]

    src = Blob(len(data),c.cast(c.c_char_p(data),c.c_void_p))
    extra = Blob(len(entropy),c.cast(c.c_char_p(entropy),c.c_void_p))
    dst = Blob()
    api = c.WinDLL('crypt32',use_last_error=True)
    fn = api.CryptUnprotectData if restore else api.CryptProtectData
    fn.argtypes = [c.POINTER(Blob),c.c_void_p,c.POINTER(Blob),c.c_void_p,c.c_void_p,c.c_uint32,c.POINTER(Blob)]
    fn.restype = c.c_int
    free = c.WinDLL('kernel32').LocalFree
    free.argtypes, free.restype = [c.c_void_p], c.c_void_p
    require(fn(c.byref(src),None,c.byref(extra),None,None,1,c.byref(dst)),
            '无法保护或恢复安装数据。请在原电脑使用相同的 Windows 账户继续')
    try:
        return c.string_at(dst.data,dst.size)
    finally:
        c.memset(dst.data,0,dst.size)
        free(dst.data)


def prepare_pages(meta, pages):
    require(len(pages) in (1,2) and meta[BLOCK:] == bytes(len(meta)-BLOCK),'Data 初始位图异常')
    dst = bytearray(meta)
    records = bytearray()
    for index, data in sorted(pages.items()):
        require(0 <= index < struct.unpack_from('<Q',meta,16)[0] and len(data) == BLOCK,'Data 页索引错误')
        dst[BLOCK+(index>>3)] |= 1 << (index&7)
        records += struct.pack('<Q',index) + data
    return bytes(dst), _dpapi(bytes(records),hashlib.sha256(dst).digest())


def open_pages(meta, protected):
    data = _dpapi(protected,hashlib.sha256(meta).digest(),restore=True)
    require(len(data) in (BLOCK+8,2*(BLOCK+8)),'安装数据长度异常')
    bitmap = bytearray(len(meta)-BLOCK)
    pages = {}
    for idx,page in struct.iter_unpack('<Q4096s',data):
        require(idx not in pages and idx < min(1<<20,struct.unpack_from('<Q',meta,16)[0]),
                '安装页超出 Data 初始容器')
        pages[idx] = page
        bitmap[idx>>3] |= 1 << (idx & 7)
    require(meta[BLOCK:] == bitmap and 4891 in pages, 'Data 初始页与位图不一致')
    return pages
