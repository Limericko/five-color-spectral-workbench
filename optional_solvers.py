"""Load the optional optimization backend only when a solver is requested."""


def _backend():
    try:
        from scipy import optimize
        return optimize
    except Exception as exc:
        raise RuntimeError(
            '优化组件加载失败，本次计算未执行。请完整解压程序包，运行“检查程序包.cmd”，'
            '并将检查结果和启动日志交给维护人员；仍可查看和导出已有十一组记录。'
        ) from exc


def lsq_linear(*args, **kwargs):
    return _backend().lsq_linear(*args, **kwargs)


def nnls(*args, **kwargs):
    return _backend().nnls(*args, **kwargs)


def minimize_scalar(*args, **kwargs):
    return _backend().minimize_scalar(*args, **kwargs)


def least_squares(*args, **kwargs):
    return _backend().least_squares(*args, **kwargs)
