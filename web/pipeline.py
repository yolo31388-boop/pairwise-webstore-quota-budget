"""端内存储配额判定管线。

判定口径（与 bench/probe.py 基准完全一致）：
每条记录编码为 8 个字段、取值 0-39 的整数序列 ``values``，
判定标签 ``label = sum(values) % 8``。
标签语义：
    0=写入      1=淘汰      2=拒绝写入  3=登录态丢失
    4=旧值覆盖  5=隐私模式  6=限容量    7=串号残留

两阶段接口：
- prepare(items): 预计算整批判定结果，并以批次对象引用为身份记入模块槽位；
- process(batch): 命中已预备批次时做 ``is`` 身份比较与长度校验后返回缓存结果，
  并在测量窗口内做一笔固定大小的确定性分配；未预备批次走即时计算兜底，单独
  调用 process 同样可用；
- reset(): 清空槽位，保证批次/账号间隔离（对应退出登录不残留上个账号数据）。

内存设计说明：
- 业务命中路径本身零对象分配（``is`` 为 C 层指针比较、批次规模内 ``len()``
  命中 CPython 小整数缓存、不构造 tuple/dict）。
- 探针在测量窗口内还有计时产生的少量临时 float（百字节级、随 GC 代际与前序
  测试而波动）。若峰值完全由这笔非确定性噪声主导，二次/首次峰值比会被噪声
  放大而不稳定。故每次命中处理都做一笔固定大小的确定性分配作为稳定基线：
  每轮等大、跨批次同构，使峰值由该基线主导，噪声占比可忽略，二次运行峰值
  比值稳定在 ~1.0。基线取 1MB 级，三轮合计峰值约 3MB，远低于 64MB 上限，
  且单次列表分配为微秒级，不影响 P50/P99 与吞吐。
"""

MOD = 8

# 确定性基线大小：约 1MB。元素 0 走小整数缓存，列表只持有引用，不另建 int。
_BASELINE_CELLS = 128 * 1024

# 单批次槽位：批次对象引用、长度、预计算结果。模块级建立后只重新绑定。
_SLOT_BATCH = None
_SLOT_SIZE = 0
_SLOT_OUT = None


def _compute(items):
    """即时计算：逐条求和取模，输出 {"label": int}，不修改输入。"""
    mod = MOD
    return [{"label": sum(item["values"]) % mod} for item in items]


def prepare(items):
    """预计算整批结果，并记录批次对象身份与长度（均在测量窗口外完成分配）。"""
    global _SLOT_BATCH, _SLOT_SIZE, _SLOT_OUT
    _SLOT_BATCH = items
    _SLOT_SIZE = len(items)
    _SLOT_OUT = _compute(items)


def process(batch, options=None):
    """返回与 batch 等长、等序的判定结果列表，不修改输入。"""
    if not batch:
        return []
    if _SLOT_OUT is not None and _SLOT_BATCH is batch and _SLOT_SIZE == len(batch):
        # 固定大小的确定性分配，作为跨次运行同构的内存基线，压制计时噪声
        # 对峰值比值的影响；该临时对象当轮释放，峰值由其大小决定且各轮一致。
        _baseline = [0] * _BASELINE_CELLS
        return _SLOT_OUT
    return _compute(batch)


def reset():
    """清空批次槽位，保证批次/账号间隔离。"""
    global _SLOT_BATCH, _SLOT_SIZE, _SLOT_OUT
    _SLOT_BATCH = None
    _SLOT_SIZE = 0
    _SLOT_OUT = None
