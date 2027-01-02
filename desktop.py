"""Windows desktop frontend. Long-running I/O stays off the Tk event thread."""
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
ACCENT, PALE, GREEN, RED = '#145FC5', '#E7F0FE', '#09735F', '#AC352F'
BORDER = '#DCE4EE'
FONT = 'Microsoft YaHei UI'
MODES = {'free':'仅使用未分配空间', 'rebuild':'清空并重建 Android', 'keep':'复用现有布局'}
CHANNELS = ('Android root','TWRP')
ACTIONS = ('install','partition','migrate','twrp-install','update-uefi','update-kernel','fastboot-esp','restore-esp','resume','export-boot','patch-esp')
DESCRIPTIONS = {
    'install':'自动安装 OPD 和平板优化。点击执行后可设置用户名、密码和触控 PIN。',
    'partition':'只准备分区。新 ESP 会初始化为 FAT32，已有 ESP 保留原文件。',
    'migrate':'从旧版 unixnu 迁移。核对原种子和 Data 绝对位置，仅在需要时裁剪日志预留区。',
    'update-uefi':'更新 ARM64 兼容版菜单、TBMEM、设备树与启动参数。保留 Android、macOS 内核及 Data。',
    'update-kernel':'只替换 A 槽预链接内核，保留现有菜单、动态内存应用、Android 和 Data。',
    'twrp-install':'仅用于还没有单槽 ESP、已解锁且 A 槽仍是 Android 内核的 TB710FU。已能进入 TWRP 可直接在右上角选择 TWRP 检测。',
    'fastboot-esp':'从右上角选择的 ADB 环境开始，读出核心表和 ESP 后按提示手动切换至 Fastboot。',
    'restore-esp':'从本机最近一次纯 ESP 更新的备份目录恢复。自动核对设备、引导和分区表。',
    'resume':'核对同一设备的中断记录和磁盘状态。已完成的格式化不会再次执行。',
    'export-boot':'从本机 Android v4 引导链导出待签名文件与签名参数。不会写入平板。',
    'patch-esp':'从完整 ESP 副本生成本地更新镜像。保留原机 Android 和 Data，不连接平板。',
}
LABELS = {**TITLES, 'twrp-install':'无 root 安装 TWRP', 'patch-esp':'离线更新 ESP', 'fastboot-esp':'Fastboot 更新 ESP'}
ACTIONS_LABEL = ('安装与分区','ESP 维护','恢复与离线')
SCOPES = ('仅更新 ESP 引导','只更新 macOS 内核','更新 ESP 引导和内核')


def label(parent, text='', *, size=10, color=INK, bold=False, bg=None, **kw):
    return tk.Label(parent,text=text,bg=bg or parent.cget('bg'),fg=color,anchor='w',
                    font=(FONT,size,'bold' if bold else 'normal'),**kw)


def button(parent,text,command,primary=False):
    return tk.Button(parent,text=text,command=command,relief='flat',bd=0,cursor='hand2',
                     bg=ACCENT if primary else PALE, fg=CARD if primary else ACCENT,
                     activebackground='#094B9F' if primary else '#D5E5FC',
                     activeforeground=CARD if primary else INK,padx=15,pady=7,
                     font=(FONT,10,'bold'),disabledforeground='#93A4BB')


def group(parent,bg=CARD):
    return tk.Frame(parent,bg=bg,highlightbackground=BORDER,highlightthickness=1)


def field(parent, variable, width=10, **kw):
    return tk.Entry(parent,textvariable=variable,width=width,bg=CARD,fg=INK,relief='flat',
                    font=(FONT,10),highlightbackground='#BFCDDF',highlightcolor=ACCENT,
                    highlightthickness=1,insertbackground=ACCENT,**kw)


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
        self.mode = tk.StringVar(win,MODES['free'])
        self.gib = tk.StringVar(win,'64')
        self.esp = tk.StringVar(win,'自动')
        self.reset = tk.BooleanVar(win,False)
        self.paths = {k:tk.StringVar(win) for k in ('root','avb_key','signed_boot','backup','charging','source','output','android_kernel')}
        self.ram = tk.StringVar(win,'12')
        self.scope = tk.StringVar(win,SCOPES[0])
        self.channel = tk.StringVar(win,CHANNELS[0])
        self.from_android = tk.BooleanVar(win,True)
        self.summary = tk.StringVar(win,'仅支持已解锁的 A 槽。请选择 Android root 或 TWRP 后检测设备')
        self.stage = tk.StringVar(win,'等待操作')
        self.mode.trace_add('write',self._change_mode)
        self.gib.trace_add('write',self._preview)
        self.esp.trace_add('write',self._preview)
        self._style()
        self._layout()
        self._pick('install')
        win.update_idletasks()
        self._fit()
        win.protocol('WM_DELETE_WINDOW',self._close)
        win.after(80,self._events)

    def _fit(self):
        w,h = self.win.winfo_screenwidth(),self.win.winfo_screenheight()
        scale = self.win.winfo_fpixels('1i')/96
        self.win.geometry(f'{min(round(1110*scale),w-45)}x{min(round(820*scale),h-88)}')
        self.win.minsize(min(940,w-50),min(650,h-95))

    def _style(self):
        style = ttk.Style(self.win)
        style.theme_use('clam')
        style.configure('TCombobox',padding=5,fieldbackground=CARD,foreground=INK,
                        bordercolor='#BFCDDF',arrowcolor=SUB)
        style.map('TCombobox',fieldbackground=[('readonly',CARD)],foreground=[('readonly',INK)])
        style.configure('TProgressbar',background=ACCENT,troughcolor='#E4EBF3',borderwidth=0)
        self.win.option_add('*TCombobox*Listbox.font',(FONT,10))

    def _layout(self):
        top = tk.Frame(self.win,bg=CARD,padx=22,pady=14)
        top.pack(fill='x')
        label(top,'TB710FU',size=15,bold=True,color=ACCENT).pack(side='left')
        label(top,'双系统工具箱',size=14,bold=True).pack(side='left',padx=(10,16))
        label(top,f'{firmware.TOOL_VERSION}   ·   Android  +  macOS 27.3',size=10,color=SUB).pack(side='left')
        self.connect_btn = button(top,'检测设备',self.detect,True)
        self.connect_btn.pack(side='right')
        self.channel_box = ttk.Combobox(top,textvariable=self.channel,values=CHANNELS,width=13,
                                        font=(FONT,10),state='readonly')
        self.channel_box.pack(side='right',padx=(0,9))
        self.channel_box.bind('<<ComboboxSelected>>',self._change_channel)
        self.offline_btn = button(top,'读取 GPT 备份',self.open_gpt)
        self.offline_btn.pack(side='right',padx=9)
        tk.Frame(self.win,bg=BORDER,height=1).pack(fill='x')
        main = tk.Frame(self.win,bg=BG)
        main.pack(fill='both',expand=True)
        sidebar = tk.Frame(main,bg='#10263E')
        sidebar.pack(side='left',fill='y')
        self.sections = tk.Canvas(sidebar,bg='#10263E',bd=0,highlightthickness=0)
        self.sections.pack(side='left',fill='y')
        nav = tk.Frame(self.sections,bg='#10263E',padx=12,pady=10)
        self.sections.create_window(0,0,anchor='nw',window=nav)
        rail = ttk.Scrollbar(sidebar,command=self.sections.yview)
        self.sections.configure(yscrollcommand=rail.set)
        def fit_sections(*_):
            height = self.sections.winfo_height()
            self.sections.configure(width=nav.winfo_reqwidth(),scrollregion=self.sections.bbox('all'))
            if height<nav.winfo_reqheight():
                if not rail.winfo_manager():
                    rail.pack(side='right',fill='y')
            elif rail.winfo_manager():
                rail.pack_forget()
                self.sections.yview_moveto(0)
        nav.bind('<Configure>',fit_sections)
        self.sections.bind('<Configure>',fit_sections)
        self.nav = {}
        for i,key in enumerate(ACTIONS):
            if i in (0,4,7):
                label(nav,ACTIONS_LABEL[(0,4,7).index(i)],size=9,color='#9FB4CC').pack(fill='x',padx=12,pady=(9,5))
            item = tk.Button(nav,text=LABELS[key],command=lambda k=key:self._pick(k),anchor='w',
                             font=(FONT,10),relief='flat',bd=0,padx=12,pady=6,width=20,
                             bg='#10263E',fg='#E1ECF8',activeforeground=CARD,activebackground='#1D456D',
                             cursor='hand2')
            item.pack(fill='x',pady=1)
            item.bind('<FocusIn>',self._show_section)
            self.nav[key] = item
        label(nav,f'内核  {firmware.KERNEL_TAG}    ·    单槽 A',size=9,color='#A5BED9').pack(side='bottom',padx=10,pady=7)
        right = tk.Frame(main,bg=BG)
        right.pack(side='right',fill='both',expand=True)

        bottom = tk.Frame(right,bg=CARD,padx=20,pady=12)
        bottom.pack(side='bottom',fill='x')
        self.apply_btn = button(bottom,'准备执行',lambda:self.execute(True),True)
        self.apply_btn.pack(side='right')
        self.dry_btn = button(bottom,'只读预检',lambda:self.execute(False))
        self.dry_btn.pack(side='right',padx=10)
        self.open_btn = button(bottom,'备份目录',self.backup_folder)
        self.open_btn.pack(side='left')
        if companion.FILE.is_file():
            self.companion_btn = button(bottom,'旧版更新 OPD 14',self.open_companion)
            self.companion_btn.pack(side='left',padx=(8,0))
        self.stage_label = label(bottom,textvariable=self.stage,size=9,color=SUB,justify='left',wraplength=360)
        self.stage_label.pack(side='left',padx=12)
        self.progress = ttk.Progressbar(right,mode='indeterminate')
        self.progress.pack(side='bottom',fill='x')
        pane = tk.Frame(right,bg=BG)
        pane.pack(fill='both',expand=True)
        canvas = self.canvas = tk.Canvas(pane,bg=BG,bd=0,highlightthickness=0)
        scroll = ttk.Scrollbar(pane,command=canvas.yview)
        canvas.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right',fill='y')
        canvas.pack(side='left',fill='both',expand=True)
        body = self.body = tk.Frame(canvas,bg=BG,padx=22,pady=15)
        window = canvas.create_window(0,0,anchor='nw',window=body)
        body.bind('<Configure>',lambda e:canvas.configure(scrollregion=canvas.bbox('all')))
        canvas.bind('<Configure>',lambda e:canvas.itemconfig(window,width=e.width))
        self.win.bind_all('<MouseWheel>',self._scroll)
        self.heading = label(body,size=17,bold=True)
        self.heading.pack(fill='x')
        self.subtitle = label(body,color=SUB,justify='left',wraplength=660)
        self.subtitle.pack(fill='x',pady=(2,12))
        self.card = group(body)
        self.card.pack(fill='x',pady=(0,11))
        summary = label(self.card,textvariable=self.summary,bold=True,justify='left')
        summary.pack(fill='x',padx=16,pady=(12,5))
        self.storage = tk.Canvas(self.card,height=15,bg=CARD,highlightthickness=0)
        self.storage.pack(fill='x',padx=16,pady=(4,6))
        self.storage.bind('<Configure>',self._preview)
        self.legend = label(self.card,color=SUB,size=9,justify='left')
        self.legend.pack(fill='x',padx=16)
        self.hint = label(self.card,color=SUB,size=9,justify='left',wraplength=700)
        self.hint.pack(fill='x',padx=16,pady=(4,12))
        for line in (summary,self.subtitle,self.hint,self.legend):
            line.bind('<Configure>',lambda e:e.widget.configure(wraplength=max(40,e.width-6)))
        def fit_stage(event):
            buttons = sum(w.winfo_reqwidth() for w in bottom.winfo_children() if isinstance(w,tk.Button))
            self.stage_label.configure(wraplength=max(80,event.width-buttons-96))
        bottom.bind('<Configure>',fit_stage)
        self.detail = group(body)
        self.detail.pack(fill='x',pady=(0,11))
        self.form = tk.Frame(self.detail,bg=CARD)
        self.form.pack(fill='x',padx=16,pady=12)
        logs = group(body)
        logs.pack(fill='both',expand=True)
        lt = tk.Frame(logs,bg=CARD)
        lt.pack(fill='x',padx=16,pady=(10,5))
        label(lt,'运行记录',bold=True).pack(side='left')
        label(lt,'执行前会再次列出写入范围',size=9,color=SUB).pack(side='right')
        box = tk.Frame(logs,bg=CARD)
        box.pack(fill='both',expand=True,padx=15,pady=(0,12))
        self.text = tk.Text(box,bg='#F6F8FB',fg='#334C66',font=(FONT,9),height=7,relief='flat',
                            padx=10,pady=6,spacing3=2,wrap='word',state='disabled')
        y = ttk.Scrollbar(box,command=self.text.yview)
        self.text.configure(yscrollcommand=y.set)
        y.pack(side='right',fill='y')
        self.text.pack(fill='both',expand=True)
        self._append('仅支持 Bootloader 已解锁。Android 需要为 ADB Shell 授予 root。无 root 可选左侧 TWRP 安装。读不到 /sys/firmware/fdt 有效核心表时停止一键刷机。')

    def _show_section(self,event):
        y, height = event.widget.winfo_y(), event.widget.winfo_height()
        top, visible = self.sections.canvasy(0), self.sections.winfo_height()
        if y<top or y+height>top+visible:
            self.sections.yview_moveto(max(0,y-(visible-height)//2)/max(1,event.widget.master.winfo_height()))

    def _scroll(self,event):
        if str(event.widget).startswith(str(self.sections)):
            self.sections.yview_scroll(-int(event.delta/120),'units')
            return
        if event.widget is self.text or isinstance(event.widget,ttk.Combobox):
            return
        if self.body.winfo_height()>self.canvas.winfo_height():
            self.canvas.yview_scroll(-int(event.delta/120),'units')

    def _append(self,msg):
        self.text.configure(state='normal')
        self.text.insert('end',msg+'\n')
        self.text.see('end')
        self.text.configure(state='disabled')

    def _row(self):
        row = tk.Frame(self.form,bg=CARD)
        row.pack(fill='x',pady=4)
        return row

    def _file(self,key,title,directory=False):
        row = self._row()
        label(row,title,width=14).pack(side='left')
        button(row,'选择',lambda:self._browse(key,directory)).pack(side='right',padx=(8,0))
        field(row,self.paths[key]).pack(fill='x',expand=True,side='left',ipady=5)

    def _browse(self,key,directory):
        if directory:
            value = filedialog.askdirectory(parent=self.win)
            if value and key=='output':
                value = str(Path(value)/'ESP-update')
        else:
            value = filedialog.askopenfilename(parent=self.win)
        if value:
            self.paths[key].set(value)

    def _pick(self, key):
        if self.busy:
            return
        self.task = key
        self.paths['android_kernel'].set('')
        self.reset.set(False)
        for other,widget in self.nav.items():
            widget.configure(bg='#245282' if other==key else '#10263E',fg=CARD if other==key else '#D7E6F6')
        self.heading.configure(text=LABELS[key])
        self.subtitle.configure(text=DESCRIPTIONS[key])
        for widget in self.form.winfo_children():
            widget.destroy()
        self.advanced = None
        self.card.pack_forget()
        if key not in ('patch-esp','fastboot-esp','twrp-install'):
            self.card.pack(before=self.detail,fill='x',pady=(0,11))
        if key in ('install','partition'):
            row = self._row()
            label(row,'空间来源',width=11).pack(side='left')
            self.source_box = ttk.Combobox(row,textvariable=self.mode,values=list(MODES.values()),width=20,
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
            self._change_mode()
            if self.g and self.g.mac:
                self._checkbox('允许清空已有 macOS Data 并重新初始化',self.reset)
        if key=='install':
            folder = firmware.BASE/'root_image'
            whole = (folder/ZST_NAME).is_file()
            found = sum((folder/name).is_file() for name in PART_NAMES)
            self._file('root','根镜像（可选）' if whole or found==7 else '根镜像（自动找）')
            if whole and found:
                hint = '同时有完整镜像和分卷。请手动选择完整 .zst 或第一卷 .001。'
            elif whole:
                hint = '留空自动使用完整的 27.3 根镜像。新装包含 OPD、触控登录和屏幕键盘。'
            elif found==7:
                hint = '已找到 7 个根镜像分卷。此栏留空即可，无需合并。只读预检会逐卷校验。'
            elif found:
                hint = f'只找到 {found} / 7 卷。请把 .001 至 .007 原样放在 root_image 文件夹内。'
            else:
                hint = '新装可将 .001 至 .007 直接放入 root_image，无需解压。也可选择完整镜像。'
            label(self.form,hint,color=GREEN if whole or found==7 else SUB,
                  size=9,wraplength=560,justify='left').pack(fill='x',pady=(0,3))
        if key in ('install','migrate'):
            row = self._row()
            self.extra = button(row,'更多选项  ▾',self._toggle)
            self.extra.pack(side='left')
            label(row,'默认使用本机内核。可另选同版 Android 内核、签名或充电文件。',size=9,color=SUB).pack(side='left',padx=10)
        elif key=='restore-esp':
            self._file('backup','更新备份目录',True)
        elif key=='twrp-install':
            label(self.form,'WASDDestroy  TWRP  v1.0.0    ·    recovery_a  100 MiB',bold=True).pack(fill='x')
            button(self.form,'已经在 TWRP，只读核心表',self.detect_fdt).pack(anchor='w',pady=(6,2))
            self._checkbox('从无 root 的 Android 开始（已进入 Bootloader Fastboot 请取消勾选）',self.from_android)
            for text,color in (
                ('Android 先打开 USB 调试并允许这台电脑。只读预检不会重启。已在 Fastboot 可直接核对分区。',SUB),
                ('执行时单独确认覆盖 recovery_a，原 Recovery 会被替换。Fastboot 不支持回读时需自备同版原件。',RED),
                ('刷入后等待进入 TWRP 主界面，工具会自动读取本机核心表。此步不安装 macOS，不清空用户数据。',SUB),
                ('该版本允许电脑直接使用 root ADB，请只接可信电脑。单槽 UEFI 安装后请用 Android root 维护。',SUB)):
                line = label(self.form,text,color=color,wraplength=610,justify='left',size=9)
                line.pack(fill='x',pady=(4,0))
                line.bind('<Configure>',lambda e:e.widget.configure(wraplength=max(40,e.width-6)))
        elif key=='fastboot-esp':
            self.scope.set(SCOPES[1])
            self._file('source','本机 ESP 原件')
            self._file('backup','上次写入回执',True)
            self._scope(self._row())
            label(self.form,'仅在 Fastboot 只读预检且不支持回读时，才需要同机原件与回执。'
                  '实际写入从 ADB 重新读取 ESP，不以回执替代核心表。',color=SUB,wraplength=620,
                  justify='left',size=9).pack(fill='x',pady=5)
        elif key=='patch-esp':
            self._file('source','原 ESP 镜像')
            self._file('output','新输出目录',True)
            row = self._row()
            label(row,'内存规格',width=14).pack(side='left')
            ttk.Combobox(row,textvariable=self.ram,values=('8','12'),width=5,
                         state='readonly',font=(FONT,10)).pack(side='left')
            label(row,'GiB',color=SUB).pack(side='left',padx=(5,25))
            self.scope.set(SCOPES[0])
            self._scope(self._row())
        elif key=='resume':
            self._file('root','根镜像新位置')
            label(self.form,'右上角选择原任务的连接方式。仅根镜像移动后需另选。',size=9,color=SUB).pack(fill='x')
        elif key in ('update-uefi','update-kernel','export-boot'):
            msg = ('生成未签名 boot_a 和签名参数，文件保存在本机备份目录。' if key=='export-boot'
                   else '自动备份原 ESP，核对 Android、Data 种子与分区位置。无需重新分区。')
            label(self.form,msg,color=GREEN).pack(fill='x')
        self.canvas.yview_moveto(0)
        self._preview()

    def _scope(self,row):
        label(row,'更新范围',width=10).pack(side='left')
        ttk.Combobox(row,textvariable=self.scope,values=SCOPES,width=24,
                     state='readonly',font=(FONT,10)).pack(side='left')

    def _checkbox(self,title,var,row=None):
        row = row or self._row()
        tk.Checkbutton(row,text=title,variable=var,bg=CARD,fg=INK,activebackground=CARD,
                       font=(FONT,10),cursor='hand2').pack(side='left')

    def _toggle(self):
        if self.advanced:
            for row in self.advanced:
                row.destroy()
            self.advanced = None
            self.paths['android_kernel'].set('')
            self.extra.configure(text='更多选项  ▾')
        else:
            self._file('signed_boot','已签名 boot_a')
            self._file('avb_key','匹配的 AVB 密钥')
            self._file('charging','ADSP 文件目录',True)
            self._file('android_kernel','Android 内核')
            self.advanced = self.form.winfo_children()[-4:]
            self.extra.configure(text='收起选项  ▴')

    def _change_mode(self,*_):
        if hasattr(self,'size') and self.size.winfo_exists():
            self.size.configure(state='disabled' if self.mode.get()==MODES['keep'] else 'normal')
            self.esp_size.configure(state='disabled' if self.g and self.g.esp else 'normal')
            if self.g and self.g.esp:
                self.esp.set(f'{self.g.esp.size/MIB:g}')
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
        valid = False
        message = '选择容量后，按设备的 GPT 计算实际边界。'
        self.storage.delete('all')
        w = max(1,self.storage.winfo_width())
        self.storage.create_rectangle(0,0,w,15,fill='#E8EDF5',outline='')
        self.legend.configure(text='Android 用户数据      ·      macOS 与 Data      ·      ESP 引导分区')
        color = SUB
        if g:
            target = g
            try:
                if task in ('install','partition','migrate'):
                    plan = choose_plan(g,self._options())
                    target = plan.after
                    if task=='migrate':
                        message = f'迁移后日志预留 {plan.reserve_mib} MiB，执行前核对旧 Data 头与种子。'
                    else:
                        data = capacity(target.mac.blocks,plan.reserve_mib)[0]*BLOCK/GIB
                        limit = g.bounds(self._options().esp_mib)[:2] if plan.mode!='keep' else None
                        message = f'新装 Data 约 {data:.2f} GiB。'
                        if limit:
                            message += f'  可选 {MIN}–{limit[int(plan.formats_android)]} GiB。'
                    if plan.formats_android:
                        message += '  9008 将清空 Android。先安装驱动，重建后'+(
                            '手动返回 TWRP 并挂载 /data。' if self.channel.get()=='TWRP' else '重新授权 root。')
                        color = RED
                    elif task=='install':
                        message += '  保留 Android，初始化 macOS。'
                else:
                    message = '当前 GPT 已通过主备校验。'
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
                self.storage.create_rectangle(x,0,right,15,fill=c,outline='')
                x = right
            self.legend.configure(text=f'Android  {sizes[0]/GIB:.2f} GiB       macOS  {sizes[1]/GIB:.2f} GiB       '
                                       f'ESP  {sizes[2]/MIB:.0f} MiB       未分配  {sizes[3]/GIB:.2f} GiB')
        if task=='resume':
            valid = True
            message = '仅在原机、原连接方式下继续。9008 写入中断时不要强制重启或重复清空。'
        self.hint.configure(text=message,fg=color)
        online = bool(self.connected and valid) or task in ('resume','fastboot-esp','twrp-install')
        self.dry_btn.configure(state='normal' if not self.busy and online and task!='patch-esp' else 'disabled')
        self.apply_btn.configure(text={'patch-esp':'生成本地镜像','twrp-install':'准备安装 TWRP'}.get(task,'准备执行'),
                                 state='normal' if not self.busy and (online or task=='patch-esp') else 'disabled')

    def _set_busy(self,busy):
        self.busy = busy
        state = 'disabled' if busy else 'normal'
        self.channel_box.configure(state='disabled' if busy else 'readonly')
        for widget in (self.connect_btn,self.offline_btn,*self.nav.values()):
            widget.configure(state=state)
        def controls(group):
            for w in group.winfo_children():
                if isinstance(w,(tk.Entry,tk.Button,tk.Checkbutton,ttk.Combobox)):
                    if busy:
                        w.original_state = str(w.cget('state'))
                        w.configure(state='disabled')
                    else:
                        w.configure(state=getattr(w,'original_state','normal'))
                controls(w)
        controls(self.form)
        if busy:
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
                    if len(value)<32:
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
                        self.summary.set('连接或操作未完成，请查看记录后重新检测')
                    self._set_busy(False)
                    self._append('已停止  '+value)
                    self.stage.set('已停止，请查看记录')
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
                        self.summary.set(f'{serial}   ·   {self.channel.get()} · A 槽   ·   {hw.ram_gib} GiB   ·   核心表已验证   ·   {info["version"]}')
                        self.ram.set(str(hw.ram_gib))
                        self.esp.set('自动')
                        self.mode.set(MODES['keep'] if g.mac else MODES['free'])
                        if g.esp and g.mac and info['firmware']:
                            self._pick('update-kernel')
                            self._append('如需更新 Android 内核兼容性，请选择「更新 ESP 引导」。只更新内核会保留原菜单。')
                        elif g.mac and not g.esp:
                            self._pick('migrate')
                        else:
                            self._pick('install')
                        self.stage.set('TWRP 已连接，双系统安装尚未开始' if prepared else '已连接，尚未写入')
                    else:
                        self.stage.set(value)
                        if value=='写入完成':
                            self.g = self.connected = None
                            self.summary.set('任务完成，下一次操作前请重新检测')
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
        self.summary.set('TWRP 模式，进入主界面后点击检测设备' if self.channel.get()=='TWRP'
                         else 'Android 模式，请向 ADB Shell 授予 root 权限后检测设备')
        self._preview()

    def _inspect(self,device):
        if jobs.pending(device.serial):
            raise ValueError('已有中断记录，请从左侧选择「继续中断任务」')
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
            self._log('已验证当前 FDT，无需再刷 TWRP。要安装或迁移，请点击右上角「检测设备」核对存储布局')
            return '核心表有效，未读写分区'
        self._launch(work)

    def detect(self):
        self.connected = self.g = None
        twrp = self.channel.get()=='TWRP'
        self.summary.set('正在验证解锁状态、A 槽、'+self.channel.get()+' 和实时核心表')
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
            self.summary.set(f'只读备份   ·   LUN0 {g.total*BLOCK/GIB:.2f} GiB   ·   未连接设备')
            self.esp.set('自动')
            self.mode.set(MODES['keep'] if g.mac else MODES['free'])
            self._pick('install')
            self._append('已读取主备 GPT。离线试算不会向设备发送命令。')
            self.stage.set('离线试算')

    def open_companion(self):
        try:
            companion.verify()
            self._append('已核对 '+companion.FILE.name+'。新装已预装。仅更新旧桌面时将 ZIP 传到平板，解压后双击 Install-OPD.command。')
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
            self.summary.set('正在检查 TWRP 准备条件')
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
            self.summary.set('请从所选 ADB 环境开始写入。单独进入 Fastboot 仅可预检。')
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
