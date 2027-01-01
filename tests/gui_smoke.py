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
    for key in desktop.ACTIONS:
        app._pick(key)
        if key in ('install','migrate'):
            app._toggle()
            assert len(app.advanced)==3
            app._toggle()
        app._set_busy(True)
        assert app.apply_btn.cget('state')=='disabled'
        app._set_busy(False)
        if key not in ('patch-esp','resume','fastboot-esp'):
            assert app.apply_btn.cget('state')=='disabled'
        assert app._options().action==key
        window.update_idletasks()
    app._pick('install')
    app.mode.set(desktop.MODES['rebuild'])
    app.gib.set('96')
    app.esp.set('320')
    options = app._options()
    assert options.mode=='rebuild' and options.gib==96 and options.esp_mib==320 and options.dry_run
    assert app.connected is None and not exceptions
    if sys.platform=='win32':
        assert ctypes.CDLL(str(firmware.BASE/'tools/libzstd.dll')).ZSTD_versionNumber() >= 10400
    window.destroy()
    print('UI OK',len(desktop.ACTIONS))

if __name__=='__main__':
    smoke()
