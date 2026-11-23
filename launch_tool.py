"""Packaged entry point: logs failures occurring before the GUI is available."""
if __name__ == '__main__':
    # This must run after PyInstaller's runtime hooks, but before Matplotlib is
    # imported, including in the spawned report worker.
    from runtime_diagnostics import configure_plot_cache
    configure_plot_cache()
    from multiprocessing import freeze_support
    freeze_support()
    from runtime_diagnostics import start_session
    from runtime_support import report_fatal_error
    import sys
    session = start_session()
    try:
        if '--self-check' in sys.argv:
            from five_color_reconstruction_tool import main
            main()
            session.finish('self_check_ok')
            exit_code = 0
        else:
            from startup_window import run_desktop
            exit_code = run_desktop(session)
    except BaseException:
        info = sys.exc_info()
        session.exception('程序启动或运行失败', info)
        session.finish('uncaught_exception')
        report_fatal_error('程序启动或运行失败', info)
        raise SystemExit(1)
    raise SystemExit(exit_code)
