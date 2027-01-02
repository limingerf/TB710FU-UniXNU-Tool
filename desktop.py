"""Windows desktop frontend. Long-running I/O stays off the Tk event thread."""
from datetime import datetime
from pathlib import Path
from queue import Queue, Empty
import threading
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, simpledialog
import os

import jobs
import enrollment
import firmware
import companion
from gpt import MIN, capacity
from layout import BLOCK, GIB, MIB, require
from offline import offline_gpt, patch_esp
from rootfs import PART_NAMES, ZST_NAME
from transport import Device, read_fdt
from workflow import Options, TITLES, snapshot, describe, inspect_boot, signing_hint, choose_plan, run_action, confirm_message

BG, CARD, INK, SUB = '#F3F6FA', '#FFFFFF', '#14283F', '#526780'
ACCENT, PALE, GREEN, RED, AMBER = '#145FC5', '#E7F0FE', '#09735F', '#AC352F', '#B26A09'
BORDER, SURFACE_ALT = '#DCE4EE', '#F8FAFD'
SIDEBAR, SIDEBAR_HOVER, SIDEBAR_ACTIVE, SIDEBAR_BAR = '#10263E', '#1A3C60', '#235080', '#67B4FF'
FONT = 'Microsoft YaHei UI'
MODES = {'free':'仅使用未分配空间', 'rebuild':'清空并重建 Android', 'keep':'复用现有布局'}
CHANNELS = ('Android root','TWRP')
ACTION_GROUPS = (
    ('装机与迁移', ('install', 'migrate', 'partition')),
    ('引导与内核维护', ('update-uefi', 'update-kernel', 'fastboot-esp')),
    ('中断与恢复', ('resume', 'restore-esp')),
    ('准备与离线工具', ('twrp-install', 'export-boot', 'patch-esp')),
)
ACTIONS = tuple(key for _, keys in ACTION_GROUPS for key in keys)
ACTIONS_LABEL = tuple(name for name, _ in ACTION_GROUPS)
DESCRIPTIONS = {
    'install':'自动安装 OPD 和平板优化。点击「准备执行」后可设置管理员用户名、系统密码和触控 PIN。',
    'partition':'只准备分区。新 ESP 会初始化为 FAT32，已有 ESP 保留原文件，不安装系统。',
    'migrate':'从旧版 B 槽 unixnu 迁移到单槽 A。核对原种子和 Data 绝对位置，仅在需要时裁剪日志预留区。',
    'update-uefi':'更新 ARM64 兼容版菜单、TBMEM、设备树与启动参数。保留 Android、macOS 内核及 Data。',
    'update-kernel':'只替换 A 槽预链接内核，保留现有菜单、动态内存应用、Android 和 Data。',
    'twrp-install':'仅用于还没有单槽 ESP、已解锁且 A 槽仍是 Android 内核的 TB710FU。已能进入 TWRP 可直接选 TWRP 通道检测。',
    'fastboot-esp':'从顶部所选 ADB 环境验证核心表并读取 ESP 后，按提示手动切入 Bootloader Fastboot 仅写 esp 分区。',
    'restore-esp':'从本机最近一次纯 ESP 更新的备份目录恢复。执行前自动核对设备序列号、引导和分区表。',
    'resume':'核对同一设备的中断记录和磁盘状态。已完成的格式化或分块不会重复执行。',
    'export-boot':'从本机 Android v4 引导链导出待签名文件与签名参数到电脑备份目录。不会写入平板。',
    'patch-esp':'从同机完整 ESP 副本生成本地更新镜像。保留原机 Android 和 Data，不连接平板。',
}
LABELS = {
    **TITLES,
    'migrate':'迁移旧版保留 Data',
    'partition':'仅划分双系统空间',
    'fastboot-esp':'Fastboot 维护 ESP',
    'twrp-install':'无 root 安装 TWRP',
    'patch-esp':'离线更新 ESP',
}
BADGES = {
    'install':(('在线写入','blue'),('支持离线试算','gray')),
    'migrate':(('在线写入','blue'),('保留 Android & Data','green')),
    'partition':(('进阶 · 仅分区','amber'),('支持离线试算','gray')),
    'update-uefi':(('已有单槽维护','green'),('UEFI #20 菜单','blue')),
    'update-kernel':(('已有单槽维护','green'),('保留原菜单','gray')),
    'fastboot-esp':(('特殊通道 · Fastboot','amber'),),
    'resume':(('应急续跑','amber'),),
    'restore-esp':(('安全回退','green'),),
    'twrp-install':(('前置准备 · 仅无 root 新机','amber'),),
    'export-boot':(('只读导出 · 不写平板','green'),),
    'patch-esp':(('纯离线 · 不连平板','gray'),),
}
APPLY_LABELS = {
    'patch-esp':'生成本地镜像',
    'twrp-install':'准备安装 TWRP',
    'export-boot':'导出签名文件',
}
SCOPES = ('仅更新 ESP 引导','只更新 macOS 内核','更新 ESP 引导和内核')
GUIDE_FILE = firmware.BASE/'工具箱简易教程.html'
TONES = {
    'blue':('#E7F0FE',ACCENT),
    'green':('#E4F5F0',GREEN),
    'amber':('#FFF3E0','#9A5B13'),
    'red':('#FDF2F2',RED),
    'gray':('#EAEFF5','#4B627A'),
}


def label(parent, text='', *, size=10, color=INK, bold=False, bg=None, anchor='w', **kw):
    return tk.Label(parent,text=text,bg=bg or parent.cget('bg'),fg=color,anchor=anchor,
                    font=(FONT,size,'bold' if bold else 'normal'),**kw)


def button(parent,text,command,primary=False,padx=15,pady=7):
    return tk.Button(parent,text=text,command=command,relief='flat',bd=0,cursor='hand2',
                     bg=ACCENT if primary else PALE, fg=CARD if primary else ACCENT,
                     activebackground='#094B9F' if primary else '#D5E5FC',
                     activeforeground=CARD if primary else INK,padx=padx,pady=pady,
                     font=(FONT,10,'bold'),disabledforeground='#93A4BB')


def ghost_button(parent,text,command,padx=10,pady=4,color='#3E5874'):
    return tk.Button(parent,text=text,command=command,relief='flat',bd=0,cursor='hand2',
                     bg=CARD,fg=color,activebackground='#EEF4FB',activeforeground=INK,
                     highlightbackground='#D3DFEC',highlightthickness=1,
                     padx=padx,pady=pady,font=(FONT,9,'bold'),disabledforeground='#9AAABD')


def group(parent,bg=CARD):
    return tk.Frame(parent,bg=bg,highlightbackground=BORDER,highlightthickness=1)


def field(parent, variable, width=10, **kw):
    return tk.Entry(parent,textvariable=variable,width=width,bg=CARD,fg=INK,relief='flat',
                    font=(FONT,10),highlightbackground='#BFCDDF',highlightcolor=ACCENT,
                    highlightthickness=1,insertbackground=ACCENT,**kw)


def pill(parent,text,tone='gray'):
    bg,fg = TONES.get(tone,TONES['gray'])
    return tk.Label(parent,text=text,bg=bg,fg=fg,padx=8,pady=2,font=(FONT,9,'bold'))


def auto_wrap(widget, container, reserve=16):
    def fit(event):
        if widget.winfo_exists():
            pad = reserve() if callable(reserve) else reserve
            target = max(80, event.width - pad)
            if abs(target - int(widget.cget('wraplength') or 0)) > 4:
                widget.configure(wraplength=target)
    container.bind('<Configure>', fit, add='+')


def banner(parent,title,body,tone='red'):
    styles = {
        'red':('#FDF2F2','#F2C6C4',RED,'#8D2621'),
        'amber':('#FFF8EC','#F2D7A8','#C67B14','#7C4D0C'),
        'blue':('#F4F8FD','#CFE0F7',ACCENT,'#244368'),
        'green':('#F3F9F7','#CBE8DF',GREEN,'#264D44'),
    }
    bg,edge,bar,fg = styles[tone]
    outer = tk.Frame(parent,bg=bg,highlightbackground=edge,highlightthickness=1)
    tk.Frame(outer,bg=bar,width=4).pack(side='left',fill='y')
    inner = tk.Frame(outer,bg=bg,padx=11,pady=8)
    inner.pack(side='left',fill='both',expand=True)
    if title:
        label(inner,title,size=9,bold=True,color=bar,bg=bg).pack(fill='x')
    msg = label(inner,body,size=9,color=fg,bg=bg,justify='left',wraplength=560)
    msg.pack(fill='x',pady=(2,0) if title else 0)
    def fit(e):
        target = max(120,e.width-34)
        if abs(target-int(msg.cget('wraplength') or 0))>4:
            msg.configure(wraplength=target)
    outer.bind('<Configure>',fit)
    return outer


class AccountDialog:
    """One transient form. The main window never retains password or PIN fields."""
    def __init__(self,parent):
        self.reply = None
        win = self.win = tk.Toplevel(parent)
        win.withdraw()
        win.title('首次安装  ·  macOS 账户与触控登录')
        win.transient(parent)
        win.configure(bg=CARD,padx=22,pady=16)
        win.resizable(False,False)
        label(win,'设置平板登录',size=15,bold=True).pack(fill='x')
        label(win,'OPD 和屏幕键盘会随系统安装。登录后请按提示允许辅助功能。',color=SUB,
              size=10).pack(fill='x',pady=(3,12))
        self.fields = []
        self.values = [tk.StringVar(win,text) for text in ('tb710fu','','','','')]
        def row(i,text):
            line = tk.Frame(win,bg=CARD)
            line.pack(fill='x',pady=4)
            label(line,text,width=13).pack(side='left')
            entry = field(line,self.values[i],width=27,show='' if i==0 else '●',exportselection=False)
            entry.pack(side='left',fill='x',expand=True,ipady=5)
            self.fields.append(entry)
        row(0,'管理员用户名')
        label(win,'小写字母开头，可用数字、下划线和连字符，最长 31 位。',size=9,color=SUB).pack(fill='x')
        row(1,'系统密码')
        row(2,'确认系统密码')
        label(win,'至少 10 个字符。建议选择屏幕键盘能直接输入的字符。',size=9,color=SUB).pack(fill='x')
        tk.Frame(win,bg=BORDER,height=1).pack(fill='x',pady=(12,6))
        self.enabled = tk.BooleanVar(win,True)
        tk.Checkbutton(win,text='用平板触控 PIN 登录和解锁（推荐）',variable=self.enabled,
                       command=self._toggle,anchor='w',font=(FONT,11,'bold'),bg=CARD,
                       activebackground=CARD,fg=ACCENT).pack(fill='x')
        self.note = label(win,size=9,color=SUB)
        self.note.pack(fill='x',pady=(0,4))
        row(3,'数字 PIN')
        row(4,'确认 PIN')
        self.error = label(win,size=9,color=RED,wraplength=450,justify='left')
        self.error.pack(fill='x',pady=5)
        footer = tk.Frame(win,bg=CARD)
        footer.pack(fill='x')
        button(footer,'继续检查安装方案',self._save,True).pack(side='right')
        button(footer,'取消',self._cancel).pack(side='right',padx=10)
        self._toggle()
        win.protocol('WM_DELETE_WINDOW',self._cancel)
        win.bind('<Escape>',lambda _:self._cancel())
        win.bind('<Return>',lambda _:self._save())
        win.update_idletasks()
        x = parent.winfo_rootx()+(parent.winfo_width()-win.winfo_reqwidth())//2
        y = parent.winfo_rooty()+(parent.winfo_height()-win.winfo_reqheight())//2
        win.geometry(f'+{max(x,0)}+{max(y,0)}')

    def _toggle(self):
        enabled = self.enabled.get()
        self.note.configure(text=('4–8 位数字。OPD 将加密保存系统密码，仍可用系统密码登录。'
                                  if enabled else '仅使用系统密码登录，登录窗口会提供无障碍键盘。'))
        for i in (3,4):
            if not enabled:
                self.values[i].set('')
            self.fields[i].configure(state='normal' if enabled else 'disabled')
        self.error.configure(text='')

    def _save(self):
        name,password,repeat,pin,again = [v.get() for v in self.values]
        enabled = self.enabled.get()
        try:
            enrollment.validate_login(name,password,pin if enabled else None,enabled)
            require(password==repeat,'两次系统密码不一致，请重新输入。')
            require(not enabled or pin==again,'两次 PIN 不一致，请重新输入。')
        except ValueError as e:
            self.error.configure(text=str(e))
            return
        self.reply = (name,password,pin if enabled else None)
        self._cancel()

    def _cancel(self):
        for var in self.values:
            var.set('')
        self.win.destroy()

    def ask(self):
        self.win.deiconify()
        self.win.grab_set()
        self.fields[0].focus_set()
        self.fields[0].selection_range(0,'end')
        self.win.wait_window()
        return self.reply


class Toolbox:
    def __init__(self, win):
        self.win = win
        win.title(f'TB710FU 双系统工具箱 {firmware.TOOL_VERSION} · {firmware.MENU_PROFILE} 内核兼容版')
        win.configure(bg=BG)
        self.q = Queue()
        self.busy = False
        self.connected = None
        self.g = None
        self.task = 'install'
        self.status_kind = 'idle'
        self.recommended = set()
        self.advanced = None
        self.advanced_box = None
        self.fb_extra_box = None
        self.warn_slot = None
        self.mode = tk.StringVar(win,MODES['free'])
        self.gib = tk.StringVar(win,'64')
        self.esp = tk.StringVar(win,'自动')
        self.reset = tk.BooleanVar(win,False)
        self.paths = {k:tk.StringVar(win) for k in ('root','avb_key','signed_boot','backup','charging','source','output','android_kernel')}
        self.ram = tk.StringVar(win,'12')
        self.scope = tk.StringVar(win,SCOPES[0])
        self.channel = tk.StringVar(win,CHANNELS[0])
        self.from_android = tk.BooleanVar(win,True)
        self.summary = tk.StringVar(win,'未连接平板 · 仅支持已解锁 A 槽（请选择连接通道后检测设备）')
        self.stage = tk.StringVar(win,'请先点击顶部「检测设备」验证平板与核心表')
        self.mode.trace_add('write',self._change_mode)
        self.gib.trace_add('write',self._preview)
        self.esp.trace_add('write',self._preview)
        self.reset.trace_add('write',self._preview)
        self._style()
        self._layout()
        self._refresh_status()
        self._pick('install')
        win.update_idletasks()
        self._fit()
        win.protocol('WM_DELETE_WINDOW',self._close)
        win.after(80,self._events)

    def _fit(self):
        w,h = self.win.winfo_screenwidth(),self.win.winfo_screenheight()
        scale = self.win.winfo_fpixels('1i')/96
        self.win.geometry(f'{min(round(1150*scale),w-45)}x{min(round(840*scale),h-84)}')
        self.win.minsize(min(960,w-50),min(660,h-95))

    def _style(self):
        style = ttk.Style(self.win)
        style.theme_use('clam')
        style.configure('TCombobox',padding=5,fieldbackground=CARD,foreground=INK,
                        bordercolor='#BFCDDF',arrowcolor=SUB)
        style.map('TCombobox',fieldbackground=[('readonly',CARD)],foreground=[('readonly',INK)])
        style.configure('TProgressbar',background=ACCENT,troughcolor='#E4EBF3',borderwidth=0)
        self.win.option_add('*TCombobox*Listbox.font',(FONT,10))

    def _layout(self):
        # 1. 顶部控制栏：品牌 + 连接通道/检测 + 轻量化全局工具
        top = tk.Frame(self.win,bg=CARD,padx=18,pady=11)
        top.pack(fill='x')
        label(top,'TB710FU',size=15,bold=True,color=ACCENT).pack(side='left')
        label(top,'双系统工具箱',size=14,bold=True).pack(side='left',padx=(8,12))
        pill(top,f'{firmware.TOOL_VERSION} · Android + macOS 27.3','gray').pack(side='left')

        self.open_btn = ghost_button(top,'备份目录',self.backup_folder)
        self.open_btn.pack(side='right')
        self.guide_btn = None
        if GUIDE_FILE.is_file():
            self.guide_btn = ghost_button(top,'简易教程',self.open_guide)
            self.guide_btn.pack(side='right',padx=(0,7))
        tk.Frame(top,bg=BORDER,width=1,height=22).pack(side='right',padx=11)
        self.connect_btn = button(top,'检测设备',self.detect,True,padx=14,pady=5)
        self.connect_btn.pack(side='right')
        self.channel_box = ttk.Combobox(top,textvariable=self.channel,values=CHANNELS,width=12,
                                        font=(FONT,10),state='readonly')
        self.channel_box.pack(side='right',padx=(6,9))
        self.channel_box.bind('<<ComboboxSelected>>',self._change_channel)
        label(top,'连接通道',size=9,color=SUB).pack(side='right')
        tk.Frame(self.win,bg=BORDER,height=1).pack(fill='x')

        # 2. 常驻设备状态条（切换任何任务页面都不隐藏）
        status_bar = tk.Frame(self.win,bg=SURFACE_ALT,padx=18,pady=7)
        status_bar.pack(fill='x')
        self.status_dot = tk.Label(status_bar,text='●',bg=SURFACE_ALT,fg='#8DA0B5',font=(FONT,10))
        self.status_dot.pack(side='left',padx=(0,7))
        self.status_actions = tk.Frame(status_bar,bg=SURFACE_ALT)
        self.status_actions.pack(side='right')
        self.summary_label = label(status_bar,textvariable=self.summary,size=9,bold=True,color='#2C445E',
                                   bg=SURFACE_ALT,justify='left',wraplength=680)
        self.summary_label.pack(side='left',fill='x',expand=True)
        auto_wrap(self.summary_label,status_bar,lambda:self.status_actions.winfo_reqwidth()+56)
        tk.Frame(self.win,bg=BORDER,height=1).pack(fill='x')

        # 3. 主区域：左侧 4 组导航 + 右侧上下可拖拽分栏
        main = tk.Frame(self.win,bg=BG)
        main.pack(fill='both',expand=True)

        sidebar = tk.Frame(main,bg=SIDEBAR)
        sidebar.pack(side='left',fill='y')

        # 侧栏底部固定区（更新 OPD 控制面板 + 内核规格，始终可见不随滚动消失）
        sidebar_footer = tk.Frame(sidebar,bg=SIDEBAR,padx=12,pady=10)
        sidebar_footer.pack(side='bottom',fill='x')
        tk.Frame(sidebar_footer,bg='#1E3A59',height=1).pack(fill='x',pady=(0,9))
        self.companion_btn = None
        if companion.FILE.is_file():
            self.companion_btn = tk.Button(
                sidebar_footer,text='更新 OPD 控制面板  ↗',command=self.open_companion,
                relief='flat',bd=0,cursor='hand2',anchor='center',
                bg='#19385A',fg='#D6E8FC',activebackground='#244D78',activeforeground=CARD,
                highlightbackground='#2A527D',highlightthickness=1,
                padx=10,pady=6,font=(FONT,9,'bold'),disabledforeground='#6D87A3')
            self.companion_btn.pack(fill='x',pady=(0,8))
        label(sidebar_footer,f'内核 {firmware.KERNEL_TAG} · {firmware.MENU_PROFILE} · 单槽 A',
              size=9,color='#8EAAC8',bg=SIDEBAR,anchor='center').pack(fill='x')

        nav_host = tk.Frame(sidebar,bg=SIDEBAR)
        nav_host.pack(side='top',fill='both',expand=True)
        self.sections = tk.Canvas(nav_host,bg=SIDEBAR,bd=0,highlightthickness=0)
        self.sections.pack(side='left',fill='both',expand=True)
        nav = tk.Frame(self.sections,bg=SIDEBAR,padx=10,pady=10)
        self.sections.create_window(0,0,anchor='nw',window=nav)
        rail = ttk.Scrollbar(nav_host,command=self.sections.yview)
        self.sections.configure(yscrollcommand=rail.set)
        def fit_sections(*_):
            height = self.sections.winfo_height()
            self.sections.configure(width=max(206,nav.winfo_reqwidth()),scrollregion=self.sections.bbox('all'))
            if height<nav.winfo_reqheight():
                if not rail.winfo_manager():
                    rail.pack(side='right',fill='y')
            elif rail.winfo_manager():
                rail.pack_forget()
                self.sections.yview_moveto(0)
        nav.bind('<Configure>',fit_sections)
        self.sections.bind('<Configure>',fit_sections)

        self.nav = {}
        self.nav_rows = {}
        self.nav_bars = {}
        self.nav_badges = {}
        for g_idx,(group_title,keys) in enumerate(ACTION_GROUPS):
            if g_idx>0:
                tk.Frame(nav,bg='#1D3856',height=1).pack(fill='x',padx=6,pady=(8,4))
            label(nav,group_title,size=9,bold=True,color='#8BA8C7',bg=SIDEBAR).pack(fill='x',padx=8,pady=(4,4))
            for key in keys:
                row = tk.Frame(nav,bg=SIDEBAR)
                row.pack(fill='x',pady=1)
                bar = tk.Frame(row,bg=SIDEBAR,width=4)
                bar.pack(side='left',fill='y',pady=3)
                rec = tk.Label(row,text='推荐',bg='#1B4B78',fg='#9DD1FF',padx=5,pady=1,font=(FONT,8,'bold'))
                item = tk.Button(row,text=LABELS[key],command=lambda k=key:self._pick(k),anchor='w',
                                 font=(FONT,10),relief='flat',bd=0,padx=10,pady=6,width=17,
                                 bg=SIDEBAR,fg='#D7E6F6',activeforeground=CARD,activebackground=SIDEBAR_HOVER,
                                 cursor='hand2',disabledforeground='#6D87A3')
                item.pack(side='left',fill='x',expand=True)
                item.bind('<FocusIn>',self._show_section)
                item.bind('<Enter>',lambda _,k=key:self._hover_nav(k,True))
                item.bind('<Leave>',lambda _,k=key:self._hover_nav(k,False))
                self.nav[key] = item
                self.nav_rows[key] = row
                self.nav_bars[key] = bar
                self.nav_badges[key] = rec

        # 右侧主区域
        right = tk.Frame(main,bg=BG)
        right.pack(side='right',fill='both',expand=True)

        # 底部纯净执行栏 + 细进度条
        bottom = tk.Frame(right,bg=CARD,padx=20,pady=11)
        bottom.pack(side='bottom',fill='x')
        self.apply_btn = button(bottom,'准备执行',lambda:self.execute(True),True)
        self.apply_btn.pack(side='right')
        self.dry_btn = button(bottom,'只读预检',lambda:self.execute(False))
        self.dry_btn.pack(side='right',padx=(0,10))
        self.stage_dot = tk.Label(bottom,text='●',bg=CARD,fg='#8DA0B5',font=(FONT,9))
        self.stage_dot.pack(side='left',padx=(0,7))
        self.stage_label = label(bottom,textvariable=self.stage,size=9,color=SUB,bg=CARD,justify='left',wraplength=420)
        self.stage_label.pack(side='left',fill='x',expand=True)
        def fit_stage(event):
            buttons = sum(w.winfo_reqwidth() for w in bottom.winfo_children() if isinstance(w,tk.Button) and w.winfo_ismapped())
            self.stage_label.configure(wraplength=max(120,event.width-buttons-76))
        bottom.bind('<Configure>',fit_stage)
        tk.Frame(right,bg=BORDER,height=1).pack(side='bottom',fill='x')

        self.progress = ttk.Progressbar(right,mode='indeterminate')
        self.progress.pack(side='bottom',fill='x')

        # 上下可拖拽分栏：上区任务面板 + 下区常驻运行记录
        self.split = tk.PanedWindow(right,orient='vertical',bg='#DCE4EE',bd=0,sashwidth=6,sashpad=0,
                                    sashrelief='flat',opaqueresize=True)
        self.split.pack(fill='both',expand=True)

        upper = tk.Frame(self.split,bg=BG)
        canvas = self.canvas = tk.Canvas(upper,bg=BG,bd=0,highlightthickness=0)
        scroll = ttk.Scrollbar(upper,command=canvas.yview)
        canvas.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right',fill='y')
        canvas.pack(side='left',fill='both',expand=True)
        body = self.body = tk.Frame(canvas,bg=BG,padx=22,pady=14)
        window = canvas.create_window(0,0,anchor='nw',window=body)
        body.bind('<Configure>',lambda e:canvas.configure(scrollregion=canvas.bbox('all')))
        canvas.bind('<Configure>',lambda e:canvas.itemconfig(window,width=e.width))
        self.win.bind_all('<MouseWheel>',self._scroll)

        # 任务抬头（标题 + 场景徽章 + 副标题）
        head_row = tk.Frame(body,bg=BG)
        head_row.pack(fill='x')
        self.heading = label(head_row,size=17,bold=True,bg=BG)
        self.heading.pack(side='left')
        self.badges_frame = tk.Frame(head_row,bg=BG)
        self.badges_frame.pack(side='left',padx=(10,0))
        self.subtitle = label(body,color=SUB,bg=BG,justify='left',wraplength=680)
        self.subtitle.pack(fill='x',pady=(3,11))
        auto_wrap(self.subtitle,body,48)

        # 磁盘空间预览卡（紧贴下方配置表单，按任务模式展示完整或紧凑视图）
        self.card = group(body)
        card_top = tk.Frame(self.card,bg=CARD)
        card_top.pack(fill='x',padx=16,pady=(11,5))
        self.card_title = label(card_top,'磁盘空间预览',size=10,bold=True)
        self.card_title.pack(side='left')
        self.card_meta = label(card_top,'',size=9,color=SUB)
        self.card_meta.pack(side='right')
        self.storage = tk.Canvas(self.card,height=16,bg=CARD,highlightthickness=0)
        self.storage.pack(fill='x',padx=16,pady=(3,6))
        self.storage.bind('<Configure>',self._preview)
        self.legend = label(self.card,color=SUB,size=9,justify='left',wraplength=680)
        self.legend.pack(fill='x',padx=16,pady=(0,4))
        self.hint = label(self.card,color=SUB,size=9,justify='left',wraplength=680)
        self.hint.pack(fill='x',padx=16,pady=(0,11))
        for line in (self.hint,self.legend):
            auto_wrap(line,self.card,36)

        # 任务配置表单卡
        self.detail = group(body)
        self.detail.pack(fill='x',pady=(0,6))
        self.form = tk.Frame(self.detail,bg=CARD)
        self.form.pack(fill='x',padx=16,pady=13)

        # 下区：常驻运行记录面板
        logs = tk.Frame(self.split,bg=CARD)
        lt = tk.Frame(logs,bg=CARD)
        lt.pack(fill='x',padx=16,pady=(8,5))
        label(lt,'运行记录',size=10,bold=True).pack(side='left')
        label(lt,'执行前会再次列出写入范围并核对序列号',size=9,color=SUB).pack(side='left',padx=(10,0))
        self.clear_log_btn = ghost_button(lt,'清空',self._clear_logs,padx=8,pady=2)
        self.clear_log_btn.pack(side='right')
        self.copy_log_btn = ghost_button(lt,'复制',self._copy_logs,padx=8,pady=2)
        self.copy_log_btn.pack(side='right',padx=(0,6))
        box = tk.Frame(logs,bg=CARD)
        box.pack(fill='both',expand=True,padx=15,pady=(0,10))
        self.text = tk.Text(box,bg='#F6F8FB',fg='#334C66',font=(FONT,9),height=7,relief='flat',
                            highlightbackground='#E2E9F2',highlightthickness=1,
                            padx=10,pady=6,spacing3=2,wrap='word',state='disabled')
        self.text.tag_configure('ts',foreground='#859BB2')
        self.text.tag_configure('info',foreground='#334C66')
        self.text.tag_configure('ok',foreground=GREEN)
        self.text.tag_configure('warn',foreground='#9A5B13')
        self.text.tag_configure('err',foreground=RED)
        y = ttk.Scrollbar(box,command=self.text.yview)
        self.text.configure(yscrollcommand=y.set)
        y.pack(side='right',fill='y')
        self.text.pack(fill='both',expand=True)

        self.split.add(upper,minsize=240,stretch='always')
        self.split.add(logs,minsize=118,height=168,stretch='never')
        self._append('仅支持 Bootloader 已解锁的 A 槽设备。Android 需要为 ADB Shell 授予 root；无 root 可在左侧「准备与离线工具」选择 TWRP 安装。读不到 /sys/firmware/fdt 有效核心表时停止一键刷机。')

    def _hover_nav(self,key,entering):
        if self.busy or key==self.task:
            return
        bg = SIDEBAR_HOVER if entering else SIDEBAR
        fg = CARD if entering else '#D7E6F6'
        self.nav_rows[key].configure(bg=bg)
        self.nav[key].configure(bg=bg,fg=fg)
        self.nav_bars[key].configure(bg=bg)

    def _refresh_nav(self):
        for key,btn in self.nav.items():
            active = key==self.task
            bg = SIDEBAR_ACTIVE if active else SIDEBAR
            fg = CARD if active else '#D7E6F6'
            self.nav_rows[key].configure(bg=bg)
            btn.configure(bg=bg,fg=fg,font=(FONT,10,'bold' if active else 'normal'))
            self.nav_bars[key].configure(bg=SIDEBAR_BAR if active else bg)
            badge = self.nav_badges[key]
            if key in self.recommended:
                badge.configure(bg='#36689E' if active else '#1B4B78',fg='#FFFFFF' if active else '#9DD1FF')
                if not badge.winfo_manager():
                    badge.pack(side='right',padx=(2,6))
            elif badge.winfo_manager():
                badge.pack_forget()

    def _refresh_status(self):
        colors = {
            'idle':('#8DA0B5','#2C445E'),
            'connected':(GREEN,'#143D34'),
            'offline':('#C67B14','#7C4D0C'),
            'error':(RED,RED),
            'busy':(ACCENT,ACCENT),
        }
        dot,fg = colors.get(self.status_kind,colors['idle'])
        self.status_dot.configure(fg=dot)
        self.summary_label.configure(fg=fg)
        for child in self.status_actions.winfo_children():
            child.destroy()
        self.offline_btn = None
        state = 'disabled' if self.busy else 'normal'
        if self.status_kind=='offline':
            b1 = ghost_button(self.status_actions,'更换备份',self.open_gpt,padx=9,pady=3)
            b1.configure(state=state)
            b1.pack(side='left',padx=(0,6))
            b2 = ghost_button(self.status_actions,'退出离线',self.exit_offline,padx=9,pady=3)
            b2.configure(state=state)
            b2.pack(side='left')
            self.offline_btn = b1
        elif self.status_kind in ('idle','error'):
            if self.channel.get()=='TWRP':
                hint_btn = ghost_button(self.status_actions,'还没装 TWRP？去安装 →',
                                        lambda:self._pick('twrp-install'),padx=9,pady=3,color=ACCENT)
                hint_btn.configure(state=state)
                hint_btn.pack(side='left',padx=(0,6))
            self.offline_btn = ghost_button(self.status_actions,'读取 GPT 备份',self.open_gpt,padx=9,pady=3)
            self.offline_btn.configure(state=state)
            self.offline_btn.pack(side='left')

    def _show_section(self,event):
        row = event.widget.master
        y, height = row.winfo_y(), row.winfo_height()
        top, visible = self.sections.canvasy(0), self.sections.winfo_height()
        if y<top or y+height>top+visible:
            self.sections.yview_moveto(max(0,y-(visible-height)//2)/max(1,row.master.winfo_height()))

    def _scroll(self,event):
        if str(event.widget).startswith(str(self.sections)):
            self.sections.yview_scroll(-int(event.delta/120),'units')
            return
        if event.widget is self.text or isinstance(event.widget,ttk.Combobox):
            return
        if self.body.winfo_height()>self.canvas.winfo_height():
            self.canvas.yview_scroll(-int(event.delta/120),'units')

    @staticmethod
    def _log_level(msg):
        if any(k in msg for k in ('已停止','失败','错误','禁止','异常')):
            return 'err'
        if any(k in msg for k in ('通过','已验证','已核对','已生成','写入完成','核心表有效','已恢复','匹配')):
            return 'ok'
        if any(k in msg for k in ('离线','9008','清空','取消','中断','未匹配','未写设备')):
            return 'warn'
        return 'info'

    def _append(self,msg,level=None):
        tag = level or self._log_level(msg)
        stamp = datetime.now().strftime('%H:%M:%S')
        self.text.configure(state='normal')
        self.text.insert('end',f'[{stamp}] ','ts')
        self.text.insert('end',msg+'\n',tag)
        self.text.see('end')
        self.text.configure(state='disabled')

    def _copy_logs(self):
        content = self.text.get('1.0','end-1c')
        self.win.clipboard_clear()
        self.win.clipboard_append(content)
        self.copy_log_btn.configure(text='已复制')
        self.win.after(1200,lambda:self.copy_log_btn.winfo_exists() and self.copy_log_btn.configure(text='复制'))

    def _clear_logs(self):
        self.text.configure(state='normal')
        self.text.delete('1.0','end')
        self.text.configure(state='disabled')
        self._append('已清空运行记录。','info')

    def _row(self,parent=None,pady=4):
        row = tk.Frame(parent or self.form,bg=(parent or self.form).cget('bg'))
        row.pack(fill='x',pady=pady)
        return row

    def _file(self,key,title,directory=False,parent=None,width=13):
        row = self._row(parent)
        label(row,title,width=width,bg=row.cget('bg')).pack(side='left')
        button(row,'选择目录' if directory else '选择',lambda:self._browse(key,directory),padx=11,pady=4).pack(side='right',padx=(8,0))
        field(row,self.paths[key]).pack(fill='x',expand=True,side='left',ipady=4)
        return row

    def _browse(self,key,directory):
        if directory:
            value = filedialog.askdirectory(parent=self.win)
            if value and key=='output':
                value = str(Path(value)/'ESP-update')
        else:
            value = filedialog.askopenfilename(parent=self.win)
        if value:
            self.paths[key].set(value)

    def _divider(self,parent=None,pady=(10,8)):
        tk.Frame(parent or self.form,bg='#E7EEF6',height=1).pack(fill='x',pady=pady)

    def _info_columns(self,left_title,left_items,left_tone,right_title,right_items,right_tone):
        grid = tk.Frame(self.form,bg=CARD)
        grid.pack(fill='x',pady=(2,6))
        grid.columnconfigure(0,weight=1,uniform='info')
        grid.columnconfigure(1,weight=1,uniform='info')
        palettes = {
            'blue':('#F4F8FD','#CFE0F7',ACCENT,'#244368'),
            'green':('#F3F9F7','#CBE8DF',GREEN,'#264D44'),
            'gray':(SURFACE_ALT,'#E3EAF3','#2C445E','#455D77'),
        }
        lines = []
        for col,(title,items,tone) in enumerate(((left_title,left_items,left_tone),(right_title,right_items,right_tone))):
            bg,edge,head,fg = palettes[tone]
            box = tk.Frame(grid,bg=bg,highlightbackground=edge,highlightthickness=1,padx=12,pady=9)
            box.grid(row=0,column=col,sticky='nsew',padx=(0,6) if col==0 else (6,0))
            label(box,title,size=9,bold=True,color=head,bg=bg).pack(fill='x',pady=(0,4))
            for item in items:
                line = label(box,'·  '+item,size=9,color=fg,bg=bg,justify='left',wraplength=260)
                line.pack(fill='x',pady=1)
                lines.append(line)
        def fit(e):
            target = max(120,(e.width-68)//2)
            for line in lines:
                if abs(target-int(line.cget('wraplength') or 0))>4:
                    line.configure(wraplength=target)
        grid.bind('<Configure>',fit)

    def _pick(self, key):
        if self.busy:
            return
        self.task = key
        self.paths['android_kernel'].set('')
        self.reset.set(False)
        self._refresh_nav()
        self.heading.configure(text=LABELS[key])
        for w in self.badges_frame.winfo_children():
            w.destroy()
        for text,tone in BADGES.get(key,()):
            pill(self.badges_frame,text,tone).pack(side='left',padx=(0,6))
        self.subtitle.configure(text=DESCRIPTIONS[key])
        for widget in self.form.winfo_children():
            widget.destroy()
        self.advanced = None
        self.advanced_box = None
        self.fb_extra_box = None
        self.warn_slot = None

        if key in ('install','partition'):
            label(self.form,'空间与分区配置',size=9,bold=True,color=SUB).pack(fill='x',pady=(0,4))
            row = self._row()
            label(row,'空间来源',width=11).pack(side='left')
            self.source_box = ttk.Combobox(row,textvariable=self.mode,values=list(MODES.values()),width=22,
                                           font=(FONT,10),state='readonly')
            self.source_box.pack(side='left')
            row = self._row()
            label(row,'macOS 总量',width=11).pack(side='left')
            self.size = ttk.Combobox(row,textvariable=self.gib,values=(32,48,64,80,96,100,128,160,192,256),
                                     width=6,font=(FONT,10))
            self.size.pack(side='left')
            label(row,'GiB',color=SUB).pack(side='left',padx=5)
            label(row,'ESP 引导区',color=SUB).pack(side='left',padx=(22,6))
            self.esp_size = ttk.Combobox(row,textvariable=self.esp,values=('自动',320,511,512,768,1024),
                                         width=6,font=(FONT,10))
            self.esp_size.pack(side='left')
            label(row,'MiB',color=SUB).pack(side='left',padx=5)
            if self.g and self.g.mac:
                self._checkbox('允许清空已有 macOS Data 并重新初始化',self.reset)
            self.warn_slot = tk.Frame(self.form,bg=CARD)
            self.warn_slot.pack(fill='x')
            self._change_mode()

        if key=='install':
            self._divider()
            folder = firmware.BASE/'root_image'
            whole = (folder/ZST_NAME).is_file()
            found = sum((folder/name).is_file() for name in PART_NAMES)
            head = self._row(pady=(0,4))
            label(head,'系统根镜像（macOS 27.3）',size=9,bold=True,color=SUB).pack(side='left')
            if whole and found:
                badge_text,badge_tone = '检测到完整镜像与分卷 · 请手动指定','amber'
                hint = '同时存在完整镜像和分卷，请在下方手动选择完整 .zst 或第一卷 .001。'
            elif whole:
                badge_text,badge_tone = '✓ 已找到完整根镜像（留空即可）','green'
                hint = '留空自动使用完整 27.3 根镜像。新装预置 OPD、触控登录和屏幕键盘。'
            elif found==7:
                badge_text,badge_tone = '✓ 已自动找到 7 / 7 分卷（留空即可）','green'
                hint = '已找到 7 个根镜像分卷，留空即可，无需解压或合并。只读预检会逐卷校验。'
            elif found:
                badge_text,badge_tone = f'! 缺少分卷（已找到 {found} / 7）','amber'
                hint = f'只找到 {found} / 7 卷，请将 .001 至 .007 原样放在 root_image 目录内。'
            else:
                badge_text,badge_tone = '未自动检测到根镜像','gray'
                hint = '新装可将 .001 至 .007 直接放入 root_image（无需解压），或点击下方手动选择。'
            pill(head,badge_text,badge_tone).pack(side='right')
            self._file('root','根镜像路径',width=11)
            hint_row = self._row(pady=(0,2))
            line = label(hint_row,hint,color=GREEN if whole or found==7 else SUB,size=9,wraplength=600,justify='left')
            line.pack(fill='x')
            auto_wrap(line,hint_row,8)

        if key=='migrate':
            self._info_columns(
                '✓ 迁移将保留',
                ('原 Android 系统与用户数据（无需 9008）','原 27.3 macOS Data 卷、账户与个人文件'),
                'green',
                '↻ 迁移将升级',
                ('转为单槽 A 架构，创建兼容 FAT32 ESP',f'升级 A 槽内核 {firmware.KERNEL_TAG} 与 {firmware.MENU_PROFILE} 兼容菜单'),
                'blue',
            )

        if key in ('install','migrate'):
            self._divider()
            row = self._row(pady=(0,2))
            self.extra = button(row,'更多高级选项  ▾',self._toggle,padx=12,pady=5)
            self.extra.pack(side='left')
            note = label(row,'默认沿用本机内核与预签名。仅需手动指定签名、AVB 密钥、ADSP 或内核时展开。',
                         size=9,color=SUB,justify='left',wraplength=420)
            note.pack(side='left',padx=10,fill='x',expand=True)
            auto_wrap(note,row,lambda:self.extra.winfo_reqwidth()+28)
            self.advanced_slot = tk.Frame(self.form,bg=CARD)
            self.advanced_slot.pack(fill='x')

        elif key=='update-uefi':
            label(self.form,'本次维护变更摘要（执行前自动备份原 ESP）',size=9,bold=True,color=SUB).pack(fill='x',pady=(0,4))
            self._info_columns(
                '↻ 本次将更新',
                (f'MENU.EFI：UEFI #20 菜单（{firmware.MENU_COMMIT[:8]}，含关机充电开关、非充电开机防护与 EDL/复位前 USB 停机）',
                 'TBMEM.EFI：动态内存应用',
                 'ADT 与 unixnu.toml：本机核心表设备树与启动参数'),
                'blue',
                '✓ 保持不变（无需重装 / 无需 9008）',
                ('原 macOS 内核、原 Android 内核与一级引导 boot_a',
                 'Android 用户数据、macOS Data 账户文件与分区表',
                 '已有的关机充电开关配置（MENU.CFG），无需根镜像且不自动重启'),
                'green',
            )
            tip_row = self._row(pady=(2,0))
            tip = label(tip_row,f'提示：升级 {firmware.TOOL_VERSION} 最新菜单（支持高级工具内关闭关机充电及 EDL 复位修复）请选择本项；若提示 Android 内核为 +0 入口，请先停下核对一级引导。',
                        size=9,color=SUB,bg=SURFACE_ALT,padx=10,pady=7,justify='left',wraplength=600)
            tip.pack(fill='x')
            auto_wrap(tip,tip_row,24)

        elif key=='update-kernel':
            label(self.form,'本次维护变更摘要（执行前自动备份原 ESP）',size=9,bold=True,color=SUB).pack(fill='x',pady=(0,4))
            self._info_columns(
                '↻ 本次将更新',
                (f'kernel.macho：A 槽预链接内核 {firmware.KERNEL_TAG}（16 KiB 页 / 32 MiB 对齐）',
                 '确认窗口会列出新旧内核 SHA-256 摘要供现场核对'),
                'blue',
                '✓ 保持不变（无需重装 / 无需 9008）',
                ('当前 ESP 启动菜单（MENU.EFI）、TBMEM 与 Android 内核',
                 'Android 用户数据、macOS Data 账户文件与分区表',
                 '无需 7 个根镜像分卷，完成后不自动重启'),
                'green',
            )
            tip_row = self._row(pady=(2,0))
            tip = label(tip_row,f'提示：本项保留原菜单不变；如需升级 {firmware.TOOL_VERSION} 最新 UEFI #20 菜单，请选左侧「更新 ESP 引导」。',
                        size=9,color=SUB,bg=SURFACE_ALT,padx=10,pady=7,justify='left',wraplength=600)
            tip.pack(fill='x')
            auto_wrap(tip,tip_row,24)

        elif key=='fastboot-esp':
            self.scope.set(SCOPES[1])
            self._scope(self._row(),width=12)
            banner(
                self.form,'在线写入流程（3 步）',
                '1. 从顶部所选 ADB 环境（Android root 或 TWRP）验证实时核心表并读取原 ESP。\n'
                '2. 按提示手动切入同机 Bootloader Fastboot（不写 GPT、不替换 boot_a、不切槽）。\n'
                '3. 核对序列号与变更清单后仅写入 esp 分区。',
                tone='blue',
            ).pack(fill='x',pady=(6,6))
            self._divider(pady=(6,6))
            row = self._row(pady=(0,2))
            self.fb_extra_btn = button(row,'仅在 Fastboot 无回读预检时填写  ▾',self._toggle_fb_extra,padx=12,pady=5)
            self.fb_extra_btn.pack(side='left')
            note = label(row,'实际在线写入请留空；仅在单独进 Fastboot 只读预检且不支持 fetch 时填写。',
                         size=9,color=SUB,justify='left',wraplength=360)
            note.pack(side='left',padx=10,fill='x',expand=True)
            auto_wrap(note,row,lambda:self.fb_extra_btn.winfo_reqwidth()+28)
            self.fb_extra_slot = tk.Frame(self.form,bg=CARD)
            self.fb_extra_slot.pack(fill='x')

        elif key=='resume':
            banner(
                self.form,'中断续跑安全须知',
                '请使用原电脑、同一 Windows 账户与原连接方式（Android root 或 TWRP）。若在 9008 写入期间中断，请保持当前状态核对，切勿强制重启或重复清空。',
                tone='amber',
            ).pack(fill='x',pady=(0,8))
            self._file('root','根镜像新位置',width=13)
            label(self.form,'仅当根镜像移动过位置时重新指定，否则留空。',size=9,color=SUB).pack(fill='x',pady=(2,0))

        elif key=='restore-esp':
            self._file('backup','更新备份目录',True,width=13)
            desc_row = self._row(pady=(4,0))
            line = label(desc_row,'选择 backups/<序列号>/esp-时间 目录。仅适用于撤回最近一次纯 ESP 更新，不能撤销分区调整、格式化或旧 B 槽迁移。',
                         size=9,color=SUB,justify='left',wraplength=600)
            line.pack(fill='x')
            auto_wrap(line,desc_row,8)

        elif key=='twrp-install':
            top_row = self._row(pady=(0,6))
            info_col = tk.Frame(top_row,bg=CARD)
            info_col.pack(side='left',fill='x',expand=True)
            label(info_col,'WASDDestroy  TWRP  v1.0.0',size=11,bold=True).pack(fill='x')
            label(info_col,'目标分区：recovery_a（100 MiB） · 随包内置并自动校验摘要',size=9,color=SUB).pack(fill='x')
            button(top_row,'已经在 TWRP？只读核对核心表',self.detect_fdt,padx=12,pady=5).pack(side='right')
            self._divider(pady=(4,8))
            self._checkbox('从无 root 的 Android 开始（已手动进入 Bootloader Fastboot 请取消勾选）',self.from_android)
            self._info_columns(
                '1. 准备工作',
                ('Android 开启 USB 调试并允许此电脑调试','只读预检不会重启；已在 Fastboot 可直接核对分区'),
                'gray',
                '2. 刷入与验证',
                ('刷入后进入 TWRP 主界面自动读取本机核心表','此步不安装 macOS，不清空用户数据；请仅接可信电脑'),
                'gray',
            )
            banner(
                self.form,'覆盖 recovery_a 风险提示',
                '执行时将单独确认覆盖 recovery_a，原 Recovery 会被替换；Fastboot 不支持回读时请先自备同版原件。单槽 UEFI 安装后 recovery_a 无法独立启动 TWRP，日常维护请使用 Android root。',
                tone='red',
            ).pack(fill='x',pady=(4,0))

        elif key=='export-boot':
            banner(
                self.form,'只读导出，不写入平板',
                '当本机原始 boot_a 未命中预签名记录且没有匹配的本地 AVB 密钥时，使用本项向本机备份目录导出 boot_a.unsigned.img 与 signing-request.json。取得签名后的 96 MiB 镜像后，回到「安装 macOS → 更多高级选项」指定即可。',
                tone='green',
            ).pack(fill='x')

        elif key=='patch-esp':
            label(self.form,'本地镜像参数（纯离线生成，不连接平板）',size=9,bold=True,color=SUB).pack(fill='x',pady=(0,4))
            self._file('source','原 ESP 镜像',width=13)
            self._file('output','新输出目录',True,width=13)
            row = self._row()
            label(row,'内存规格',width=13).pack(side='left')
            ttk.Combobox(row,textvariable=self.ram,values=('8','12'),width=5,
                         state='readonly',font=(FONT,10)).pack(side='left')
            label(row,'GiB',color=SUB).pack(side='left',padx=(5,24))
            self.scope.set(SCOPES[0])
            self._scope(self._row(),width=13)

        self.canvas.yview_moveto(0)
        self._preview()

    def _scope(self,row,width=12):
        label(row,'更新范围',width=width).pack(side='left')
        ttk.Combobox(row,textvariable=self.scope,values=SCOPES,width=24,
                     state='readonly',font=(FONT,10)).pack(side='left')

    def _checkbox(self,title,var,row=None):
        row = row or self._row()
        tk.Checkbutton(row,text=title,variable=var,bg=CARD,fg=INK,activebackground=CARD,
                       font=(FONT,10),cursor='hand2').pack(side='left')

    def _toggle(self):
        if self.advanced:
            if self.advanced_box is not None:
                self.advanced_box.destroy()
            self.advanced_box = None
            self.advanced = None
            self.paths['android_kernel'].set('')
            self.extra.configure(text='更多高级选项  ▾')
        else:
            box = tk.Frame(self.advanced_slot,bg=SURFACE_ALT,highlightbackground='#E1E9F2',
                           highlightthickness=1,padx=12,pady=10)
            box.pack(fill='x',pady=(6,0))
            label(box,'启动签名覆盖（二选一，命中预签名时留空）',size=9,bold=True,color='#4B637C',bg=SURFACE_ALT).pack(fill='x',pady=(0,2))
            r1 = self._file('signed_boot','已签名 boot_a',parent=box,width=13)
            r2 = self._file('avb_key','匹配的 AVB 密钥',parent=box,width=13)
            tk.Frame(box,bg='#E5ECF4',height=1).pack(fill='x',pady=(6,6))
            label(box,'可选固件覆盖（一般留空）',size=9,bold=True,color='#4B637C',bg=SURFACE_ALT).pack(fill='x',pady=(0,2))
            r3 = self._file('charging','ADSP 文件目录',True,parent=box,width=13)
            r4 = self._file('android_kernel','Android 内核',parent=box,width=13)
            self.advanced_box = box
            self.advanced = [r1,r2,r3,r4]
            self.extra.configure(text='收起高级选项  ▴')

    def _toggle_fb_extra(self):
        if self.fb_extra_box:
            self.fb_extra_box.destroy()
            self.fb_extra_box = None
            self.fb_extra_btn.configure(text='仅在 Fastboot 无回读预检时填写  ▾')
        else:
            box = tk.Frame(self.fb_extra_slot,bg=SURFACE_ALT,highlightbackground='#E1E9F2',
                           highlightthickness=1,padx=12,pady=10)
            box.pack(fill='x',pady=(6,0))
            self._file('source','本机 ESP 原件',parent=box,width=13)
            self._file('backup','上次写入回执',True,parent=box,width=13)
            self.fb_extra_box = box
            self.fb_extra_btn.configure(text='收起无回读预检项  ▴')

    def _change_mode(self,*_):
        if hasattr(self,'size') and self.size.winfo_exists():
            self.size.configure(state='disabled' if self.mode.get()==MODES['keep'] else 'normal')
            self.esp_size.configure(state='disabled' if self.g and self.g.esp else 'normal')
            if self.g and self.g.esp:
                self.esp.set(f'{self.g.esp.size/MIB:g}')
        if self.warn_slot is not None and self.warn_slot.winfo_exists():
            for child in self.warn_slot.winfo_children():
                child.destroy()
            if self.task in ('install','partition') and self.mode.get()==MODES['rebuild']:
                after = '手动返回 TWRP 并挂载 /data。' if self.channel.get()=='TWRP' else '重新开启 USB 调试并授权 root。'
                banner(
                    self.warn_slot,'高风险提示：清空并重建 Android',
                    '此模式会进入 9008 并清除 Android 应用、照片与内部存储。请先备份个人资料并安装 QDLoader 9008 驱动；重建后需'+after,
                    tone='red',
                ).pack(fill='x',pady=(6,2))
        self._preview()

    def _path(self,key):
        text = self.paths[key].get().strip().strip('"')
        return Path(text).expanduser() if text else None

    def _options(self,apply=False):
        o = Options(action=self.task,dry_run=not apply)
        if self.task in ('install','partition'):
            o.mode = next(k for k,v in MODES.items() if v==self.mode.get())
            if o.mode!='keep':
                require(self.gib.get().strip().isdigit(),'输入整数 GiB 或从列表选择')
                o.gib = int(self.gib.get().strip())
            if not (self.g and self.g.esp) and self.esp.get().strip() not in ('自动',''):
                require(self.esp.get().strip().isdigit(),'请输入整数 MiB')
                o.esp_mib = int(self.esp.get().strip())
            o.reset_macos = self.reset.get()
        if self.task in ('install','resume'):
            o.root = self._path('root')
        if self.task in ('install','migrate'):
            o.avb_key,o.signed_boot,o.charging = (self._path(k) for k in ('avb_key','signed_boot','charging'))
            o.android_kernel = self._path('android_kernel')
        if self.task=='restore-esp':
            o.backup = self._path('backup')
        return o

    def _preview(self,*_):
        if not hasattr(self,'storage'):
            return
        g,task = self.g,self.task
        show_full = task in ('install','partition','migrate')
        show_compact = bool(g) and task in ('update-uefi','update-kernel','restore-esp','resume','export-boot')
        self.card.pack_forget()
        if show_full or show_compact:
            self.card.pack(before=self.detail,fill='x',pady=(0,10))

        valid = False
        message = '检测设备或读取 GPT 备份后，按本机分区表实时计算实际边界。'
        self.card_title.configure(text='分区空间与容量预览（实时联动）' if show_full else '当前设备分区布局')
        self.card_meta.configure(text=f'LUN0 {g.total*BLOCK/GIB:.2f} GiB' if g else '尚未载入 GPT')
        self.storage.delete('all')
        w = max(1,self.storage.winfo_width())
        self.storage.create_rectangle(0,0,w,16,fill='#E8EDF5',outline='')
        self.legend.configure(text='■ Android 用户数据      ■ macOS 与 Data      ■ ESP 引导区      ■ 未分配空间')
        color = SUB
        if g:
            target = g
            try:
                if task in ('install','partition','migrate'):
                    plan = choose_plan(g,self._options())
                    target = plan.after
                    if task=='migrate':
                        message = f'迁移后日志预留 {plan.reserve_mib} MiB，执行前核对旧 Data 头与种子。'
                        color = GREEN
                    else:
                        data = capacity(target.mac.blocks,plan.reserve_mib)[0]*BLOCK/GIB
                        limit = g.bounds(self._options().esp_mib)[:2] if plan.mode!='keep' else None
                        message = f'新装 Data 约 {data:.2f} GiB。'
                        if limit:
                            message += f'  可选 {MIN}–{limit[int(plan.formats_android)]} GiB。'
                    if plan.formats_android:
                        message += '  9008 将清空 Android。'
                        color = RED
                    elif task=='install':
                        message += '  保留 Android，初始化 macOS。'
                        color = GREEN
                else:
                    message = '当前 GPT 已通过主备校验，纯维护操作不会修改分区边界。'
                    color = GREEN
                valid = True
            except (ValueError,StopIteration) as exc:
                message,color = str(exc),RED
                if task in ('install','partition') and self.mode.get()==MODES['free'] and '保留 Android 上限' in message:
                    message += '  备份后可选择「清空并重建 Android」（需 9008）。'
            sizes = [target.user.size,target.mac.size if target.mac else 0,target.esp.size if target.esp else 0]
            space = (target.high+1-target.low)*BLOCK-sum(p.size for p in target.parts.values())
            sizes.append(max(0,space))
            x = 0
            for i,(n,c) in enumerate(zip(sizes,('#198670','#2F6EDB','#D79325','#D8E1EC'))):
                if not n:
                    continue
                right = min(w,max(x+3,round(w*sum(sizes[:i+1])/sum(sizes))))
                self.storage.create_rectangle(x,0,right,16,fill=c,outline='')
                x = right
            self.legend.configure(text=f'Android {sizes[0]/GIB:.2f} GiB     ·     macOS {sizes[1]/GIB:.2f} GiB     ·     '
                                       f'ESP {sizes[2]/MIB:.0f} MiB     ·     未分配 {sizes[3]/GIB:.2f} GiB')
        if task=='resume':
            valid = True
            message = '仅在原机、原连接方式下继续。9008 写入中断时不要强制重启或重复清空。'
            color = '#9A5B13'
        self.hint.configure(text=message,fg=color)

        online = bool(self.connected and valid) or task in ('resume','fastboot-esp','twrp-install')
        self.dry_btn.configure(state='normal' if not self.busy and online and task!='patch-esp' else 'disabled')
        if task=='patch-esp':
            if self.dry_btn.winfo_manager():
                self.dry_btn.pack_forget()
        elif not self.dry_btn.winfo_manager():
            self.dry_btn.pack(side='right',padx=(0,10))
        self.apply_btn.configure(text=APPLY_LABELS.get(task,'准备执行'),
                                 state='normal' if not self.busy and (online or task=='patch-esp') else 'disabled')
        if not self.busy:
            self._update_idle_stage(valid,online)

    def _update_idle_stage(self,valid,online):
        task = self.task
        if task=='patch-esp':
            self.stage_dot.configure(fg=GREEN)
            self.stage_label.configure(fg=GREEN)
            self.stage.set('纯离线模式：无需连接平板，选择文件后即可生成')
        elif not self.connected and task not in ('resume','fastboot-esp','twrp-install'):
            if self.g:
                self.stage_dot.configure(fg='#C67B14')
                self.stage_label.configure(fg='#7C4D0C')
                self.stage.set('当前为离线 GPT 试算，连接真实平板检测后方可执行')
            else:
                self.stage_dot.configure(fg='#8DA0B5')
                self.stage_label.configure(fg=SUB)
                self.stage.set('请先点击顶部「检测设备」验证平板与核心表')
        elif self.connected and not valid:
            self.stage_dot.configure(fg=RED)
            self.stage_label.configure(fg=RED)
            self.stage.set('当前方案未通过校验，请调整分区设置或查看上方提示')
        elif online:
            self.stage_dot.configure(fg=GREEN)
            self.stage_label.configure(fg=GREEN)
            self.stage.set('已就绪：建议先点「只读预检」，核对无误后再准备执行')

    def _set_busy(self,busy):
        self.busy = busy
        state = 'disabled' if busy else 'normal'
        self.channel_box.configure(state='disabled' if busy else 'readonly')
        for widget in (self.connect_btn,self.open_btn,self.guide_btn,self.companion_btn,*self.nav.values()):
            if widget is not None:
                widget.configure(state=state)
        self._refresh_status()
        def controls(container):
            for w in container.winfo_children():
                if isinstance(w,(tk.Entry,tk.Button,tk.Checkbutton,ttk.Combobox)):
                    if busy:
                        w.original_state = str(w.cget('state'))
                        w.configure(state='disabled')
                    else:
                        w.configure(state=getattr(w,'original_state','normal'))
                controls(w)
        controls(self.form)
        if busy:
            self.stage_dot.configure(fg=ACCENT)
            self.stage_label.configure(fg=ACCENT)
            self.progress.start(12)
        else:
            self.progress.stop()
        self._preview()

    def _launch(self,work):
        if self.busy:
            return
        self._set_busy(True)
        self.stage.set('正在处理…')
        def run():
            try:
                result = work()
            except Exception as error:
                self.q.put(('error',str(error) or type(error).__name__))
            else:
                self.q.put(('done',result))
        threading.Thread(target=run,daemon=False).start()

    def _log(self,msg):
        self.q.put(('line',msg))

    def _ask(self,job):
        return self._confirm(confirm_message(job),job.s['serial'])

    def _confirm(self,message,serial):
        response = Queue()
        self.q.put(('confirm',(message,serial,response)))
        return response.get()

    def _events(self):
        try:
            while True:
                kind,value = self.q.get_nowait()
                if kind=='line':
                    self._append(value)
                    if len(value)<36:
                        self.stage.set(value)
                elif kind=='confirm':
                    text,serial,answer = value
                    self.stage.set('等待确认')
                    try:
                        entered = simpledialog.askstring('最终确认',text+f'\n\n输入本机序列号 {serial} 确认执行。',
                                                         parent=self.win)
                        ok = entered is not None and entered.strip()==serial
                    except Exception:
                        ok = False
                    answer.put(ok)
                    self.stage.set('执行中' if ok else '已取消')
                elif kind=='error':
                    if self.task!='patch-esp':
                        self.connected = self.g = None
                        self.recommended = set()
                        self.status_kind = 'error'
                        self.summary.set('连接或操作未完成，请查看下方运行记录后重新检测')
                    self._set_busy(False)
                    self._refresh_nav()
                    self._append('已停止  '+value,'err')
                    self.stage_dot.configure(fg=RED)
                    self.stage_label.configure(fg=RED)
                    self.stage.set('已停止，请查看下方运行记录')
                    if '无法取得 root' in value:
                        if messagebox.askyesno('Android 没有 root',value+'\n\n打开可选的 TWRP 准备页？仅打开说明，不会刷入。',parent=self.win):
                            self._pick('twrp-install')
                    elif '取消' not in value:
                        messagebox.showerror('操作已停止',value,parent=self.win)
                elif kind=='done':
                    self._set_busy(False)
                    if isinstance(value,tuple):
                        serial,g,hw,info,twrp = value
                        prepared = self.task=='twrp-install' and twrp
                        self.channel.set(CHANNELS[int(twrp)])
                        self.connected = (serial,g.writes(),hw.ram_gib,hw.mpidrs)
                        self.g = g
                        self.status_kind = 'connected'
                        self.summary.set(f'已连接 {serial} · {self.channel.get()} · A 槽 · {hw.ram_gib} GiB · FDT 已验 · {info["version"]}')
                        self.ram.set(str(hw.ram_gib))
                        self.esp.set('自动')
                        self.mode.set(MODES['keep'] if g.mac else MODES['free'])
                        if g.esp and g.mac and info['firmware']:
                            self.recommended = {'update-uefi','update-kernel'}
                            self._pick('update-uefi')
                            self._append(f'已检测到现有单槽双系统：升级最新 UEFI 菜单（{firmware.MENU_COMMIT[:8]}，含关机充电开关）请用「更新 ESP 引导」，仅换内核保留原菜单请选「更新 macOS 内核」。','ok')
                        elif g.mac and not g.esp:
                            self.recommended = {'migrate'}
                            self._pick('migrate')
                        else:
                            self.recommended = {'install'}
                            self._pick('install')
                        self._refresh_status()
                        self.stage_dot.configure(fg=GREEN)
                        self.stage_label.configure(fg=GREEN)
                        self.stage.set('TWRP 已连接，双系统安装尚未开始' if prepared else '已连接并验证核心表，尚未写入')
                    else:
                        self.stage_dot.configure(fg=GREEN)
                        self.stage_label.configure(fg=GREEN)
                        self.stage.set(value)
                        if value=='写入完成':
                            self.g = self.connected = None
                            self.recommended = set()
                            self.status_kind = 'idle'
                            self.summary.set('任务完成，下一次操作前请重新检测设备')
                            self._refresh_nav()
                            self._refresh_status()
                            self._preview()
                            tip = f'分区回读通过，当前仍在 A 槽 {self.channel.get()}。'
                            if self.task in ('install','resume','migrate'):
                                tip += '\n\n下次重启建议先确认 Android 正常，再从菜单选 macOS。' \
                                       '安卓双启动未充分实测，请自行测试。'
                            if self.task=='install':
                                tip += '\n\n首次登录若出现系统密码页，可用屏幕键盘。进入桌面后按提示允许 OPD 的辅助功能。'
                            messagebox.showinfo('完成',tip,parent=self.win)
        except Empty:
            pass
        finally:
            self.win.after(80,self._events)

    def _change_channel(self,event=None):
        self.connected = self.g = None
        self.recommended = set()
        self.status_kind = 'idle'
        self.summary.set('TWRP 模式 · 进入 TWRP 主界面后点击顶部「检测设备」' if self.channel.get()=='TWRP'
                         else 'Android root 模式 · 向 ADB Shell 授予 root 权限后点击顶部「检测设备」')
        self._refresh_nav()
        self._refresh_status()
        self._change_mode()

    def _inspect(self,device):
        if jobs.pending(device.serial):
            raise ValueError('已有中断记录，请从左侧「中断与恢复」选择「继续中断任务」')
        g,hw,status = snapshot(device)
        describe(device,g,hw,status,self._log)
        boot = device.read_part('boot_a')
        info = inspect_boot(boot)
        if info['firmware']:
            from bootchain import resident
            self._log('A 槽 UEFI 固件 '+resident(boot,hw.ram_gib)[:16])
        else:
            self._log('Android 内核 '+info['android_sha256'][:16])
            self._log(signing_hint(info))
        return device.serial,g,hw,info,device.twrp

    def detect_fdt(self):
        self.channel.set('TWRP')
        self._change_channel()
        def work():
            read_fdt(twrp=True,log=self._log)
            self._log('已验证当前 FDT，无需再刷 TWRP。要安装或迁移，请点击顶部「检测设备」核对存储布局')
            return '核心表有效，未读写分区'
        self._launch(work)

    def detect(self):
        self.connected = self.g = None
        self.recommended = set()
        self.status_kind = 'busy'
        twrp = self.channel.get()=='TWRP'
        self.summary.set('正在验证解锁状态、A 槽、'+self.channel.get()+' 和实时核心表…')
        self._refresh_nav()
        self._refresh_status()
        self._launch(lambda:self._inspect(Device(twrp=twrp)))

    def open_gpt(self):
        folder = filedialog.askdirectory(title='选择含主备 GPT 的目录',parent=self.win)
        if folder:
            try:
                g = offline_gpt(folder)
            except Exception as exc:
                messagebox.showerror('无法读取 GPT',str(exc),parent=self.win)
                return
            self.g,self.connected = g,None
            self.recommended = {'install'}
            self.status_kind = 'offline'
            self.summary.set(f'离线试算模式 · LUN0 {g.total*BLOCK/GIB:.2f} GiB · 未连接设备（不发送任何设备命令）')
            self.esp.set('自动')
            self.mode.set(MODES['keep'] if g.mac else MODES['free'])
            self._refresh_status()
            self._pick('install')
            self._append('已读取主备 GPT。离线试算不会向设备发送命令。','warn')

    def exit_offline(self):
        if self.busy:
            return
        self.g = self.connected = None
        self.recommended = set()
        self.status_kind = 'idle'
        self.summary.set('未连接平板 · 仅支持已解锁 A 槽（请选择连接通道后检测设备）')
        self._refresh_nav()
        self._refresh_status()
        self._preview()
        self._append('已退出离线 GPT 试算模式。','info')

    def open_guide(self):
        if not GUIDE_FILE.is_file():
            messagebox.showinfo('简易教程','未在工具箱目录找到 工具箱简易教程.html。',parent=self.win)
            return
        if os.name=='nt':
            os.startfile(GUIDE_FILE)
        else:
            self._append(str(GUIDE_FILE))

    def open_companion(self):
        try:
            companion.verify()
            self._append('已核对 '+companion.FILE.name+'。新装已预装。仅更新旧桌面时将 ZIP 传到平板，解压后双击 Install-OPD.command。','ok')
            if os.name=='nt':
                os.startfile(companion.FILE.parent)
        except (OSError,ValueError) as exc:
            messagebox.showerror('配套包异常',str(exc),parent=self.win)

    def backup_folder(self):
        path = jobs.BACKUPS
        if not path.exists():
            messagebox.showinfo('备份目录','首次执行后会在工具箱的 backups 目录保留回退文件。',parent=self.win)
            return
        if os.name=='nt':
            os.startfile(path)
        else:
            self._append(str(path))

    def execute(self,apply):
        if self.busy:
            return
        twrp_mode = self.channel.get()=='TWRP'
        if self.task=='twrp-install':
            import twrp
            from_android = self.from_android.get()
            expected = self.connected[0] if self.connected else None
            self.connected = self.g = None
            self.status_kind = 'busy'
            self.summary.set('正在检查 TWRP 准备条件…')
            self._refresh_status()
            def bootstrap():
                device = twrp.prepare(expected,apply=apply,from_android=from_android,confirm=self._confirm,log=self._log)
                return self._inspect(device) if device else '只读预检结束，详见记录'
            self._launch(bootstrap)
            return
        if self.task=='fastboot-esp':
            from fastboot_esp import maintain as run_fastboot
            source, backup = self._path('source'), self._path('backup')
            expected_serial = self.connected[0] if apply and self.connected else None
            scope = self.scope.get()
            self.connected = self.g = None
            self.status_kind = 'busy'
            self.summary.set('请从所选 ADB 环境开始写入；单独进入 Fastboot 仅可预检。')
            self._refresh_status()
            def maintain():
                result = run_fastboot(expected_serial,twrp=twrp_mode,source=source,backup=backup,apply=apply,
                                kernel=scope==SCOPES[2],kernel_only=scope==SCOPES[1],
                                confirm=self._confirm,log=self._log)
                if not result['written']:
                    return '未写设备，详见记录'
                return 'Fastboot 已回读核对' if result['full_readback'] else '已发送并写入，设备不支持回读'
            self._launch(maintain)
            return
        if self.task=='patch-esp':
            source,output = self._path('source'),self._path('output')
            if not source or not output:
                messagebox.showerror('缺少输入','请选择完整 ESP 镜像和新的输出目录。',parent=self.win)
                return
            ram,scope = int(self.ram.get()),self.scope.get()
            def local():
                report = patch_esp(source,output,ram,kernel=scope==SCOPES[2],kernel_only=scope==SCOPES[1])
                self._log(f'已生成 {output}，SHA-256  {report["sha256"]}')
                return '本地镜像已生成'
            self._launch(local)
            return
        try:
            opt = self._options(apply)
            password = pin = None
            if self.task=='install' and apply:
                answer = AccountDialog(self.win).ask()
                if answer is None:
                    return
                opt.username,password,pin = answer
                opt.enable_pin = pin is not None
        except ValueError as exc:
            messagebox.showerror('检查输入',str(exc),parent=self.win)
            return
        binding = self.connected
        def perform():
            device = Device(binding[0] if binding else None,twrp=twrp_mode)
            run_action(device,opt,password=password,pin=pin,confirm=self._ask,log=self._log,expected=binding)
            if opt.dry_run:
                return '只读预检通过'
            return '签名请求已导出' if opt.action=='export-boot' else '写入完成'
        self._launch(perform)

    def _close(self):
        if self.busy:
            messagebox.showinfo('任务正在进行','请等待当前读写或校验结束。',parent=self.win)
        else:
            self.win.destroy()


def launch():
    if os.name=='nt':
        import ctypes
        ctypes.windll.user32.SetProcessDPIAware()
    root = tk.Tk()
    Toolbox(root)
    root.mainloop()
