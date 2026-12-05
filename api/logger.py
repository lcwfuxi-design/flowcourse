import sys

from loguru import logger
from tqdm import tqdm

tqdm_stream = sys.stderr

# 日志缓冲区，用于在手动答题时缓存后台日志，答题结束后统一输出
log_buffer = []
MAX_LOG_BUFFER_SIZE = 1000


def tqdm_sink(msg):
    manual_locked = False
    try:
        # 动态获取 api.answer 模块中的 TikuManual 锁，避免循环导入
        if 'api.answer' in sys.modules:
            TikuManual = getattr(sys.modules['api.answer'], 'TikuManual', None)
            if TikuManual and getattr(TikuManual, '_manual_lock', None):
                manual_locked = TikuManual._manual_lock.locked()
    except (AttributeError, KeyError, ImportError):
        pass

    if manual_locked:
        if len(log_buffer) < MAX_LOG_BUFFER_SIZE:
            log_buffer.append(msg)
    else:
        if log_buffer:
            for buffered_msg in log_buffer:
                tqdm.write(buffered_msg.rstrip(), file=tqdm_stream)
            log_buffer.clear()
        tqdm.write(msg.rstrip(), file=tqdm_stream)
    tqdm_stream.flush()


logger.remove()
# colorize 只在真正的终端里开启。
# 界面通过管道（PIPE）读取 stderr，isatty() 为 False，此时若仍上色，
# ANSI 转义码（\x1b[32m 之类）会原样传到网页上，显示成乱码。
logger.add(tqdm_sink, colorize=sys.stderr.isatty(), enqueue=True)
# 不使用 rotation：Windows 上多个进程/线程持有同一日志文件句柄时，
# loguru 轮转要 rename 文件会失败（PermissionError: WinError 32），
# 随后每写一行都抛一次 traceback，把正常日志完全淹没。
# 改为固定单文件，由外部按需清理；文件过大时手动归档即可。
logger.add("chaoxing.log", encoding="utf-8", enqueue=True, catch=True, level="TRACE")
