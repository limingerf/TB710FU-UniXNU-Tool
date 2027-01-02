"""No USB operations. Also runs as a standalone probe inside the extracted Windows ZIP."""
import ctypes
import sys
import tkinter as tk
import desktop
import firmware

def smoke():
    window = tk.Tk()
    window.withdraw()
    exceptions = []
    window.report_callback_exception = lambda _,error,tb: exceptions.append(error)
    app = desktop.Toolbox(window)
    assert len(desktop.ACTION_GROUPS)==4 and len(desktop.ACTIONS)==11
    if app.companion_btn is not None:
        assert '更新 OPD 控制面板' in app.companion_btn.cget('text')
    for key in desktop.ACTIONS:
        app._pick(key)
        if key in ('install','migrate'):
            app._toggle()
            assert len(app.advanced)==4
            app.paths['android_kernel'].set('sample-boot.img')
            assert app._options().android_kernel.name=='sample-boot.img'
            app._toggle()
            assert app._options().android_kernel is None
        if key=='fastboot-esp':
            assert app.fb_extra_box is None
            app._toggle_fb_extra()
            assert app.fb_extra_box is not None
            app._toggle_fb_extra()
            assert app.fb_extra_box is None
        app._set_busy(True)
        assert app.apply_btn.cget('state')=='disabled'
        app._set_busy(False)
        if key not in ('patch-esp','resume','fastboot-esp','twrp-install'):
            assert app.apply_btn.cget('state')=='disabled'
        assert app._options().action==key
        window.update_idletasks()
    app._pick('twrp-install')
    assert app.from_android.get() and app.apply_btn.cget('text')=='准备安装 TWRP'
    assert app.dry_btn.cget('state')=='normal' and app.channel.get()=='Android root'
    app.connected = ('TEST0001',[],12,())
    app.channel.set('TWRP')
    app._change_channel()
    assert app.connected is None and app.channel.get()=='TWRP'
    app._pick('install')
    app.mode.set(desktop.MODES['rebuild'])
    assert app.warn_slot.winfo_children()
    app.gib.set('96')
    app.esp.set('320')
    options = app._options()
    assert options.mode=='rebuild' and options.gib==96 and options.esp_mib==320 and options.dry_run
    app._clear_logs()
    assert '已清空运行记录' in app.text.get('1.0','end')
    assert app.connected is None and not exceptions
    if sys.platform=='win32':
        assert ctypes.CDLL(str(firmware.BASE/'tools/libzstd.dll')).ZSTD_versionNumber() >= 10400
    dialog = desktop.AccountDialog(window)
    assert dialog.enabled.get() and dialog.values[0].get()=='tb710fu'
    for value,text in zip(dialog.values,('qa_tablet','synthetic-test','synthetic-test','001247','002147')):
        value.set(text)
    dialog._save()
    assert dialog.reply is None and dialog.error.cget('text') and dialog.fields[3].cget('show')
    dialog.values[-1].set('001247')
    dialog._save()
    assert dialog.reply == ('qa_tablet','synthetic-test','001247') and not any(v.get() for v in dialog.values)
    dialog = desktop.AccountDialog(window)
    dialog.values[1].set('synthetic-skip')
    dialog.values[2].set('synthetic-skip')
    dialog.values[3].set('0012')
    dialog.enabled.set(False)
    dialog._toggle()
    assert not dialog.values[3].get() and dialog.fields[4].cget('state')=='disabled'
    dialog._save()
    assert dialog.reply == ('tb710fu','synthetic-skip',None)
    window.destroy()
    print('UI OK',len(desktop.ACTIONS))

if __name__=='__main__':
    smoke()
