from collections import namedtuple

# 全项目统一的下载结果：channels / fetch / batch 都返回它，避免各自造状态
Result = namedtuple('Result', 'ok reason skipped path', defaults=('',))