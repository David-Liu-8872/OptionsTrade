# ETF 与卖 Put 的长期对照研究

固定历史快照截至 2026-12-18。仅产生研究结果，不写模拟账本，不参与交易信号。以下命令从仓库根目录运行，原始数据保存在项目外。

```sh
uv run --directory backend python scripts/research_allocation.py --download --data /tmp/option-allocation --output /tmp/allocation-study.json
```

去掉 --download 可复用同一份本地价格。结果记录规范化输入的 SHA-256 校验值。复权序列可能随供应商修订。重新下载两次，分段年化结果保留两位小数一致，最大回撤的最大差异为 0.01 个百分点。

## 假设和判断

主问题是按波动择时替换一部分股票敞口为有担保的卖 Put 组合，能否提高相同配置的收益。首先比较 trend 和 overlay。按月末收盘数据计算 12 个月总回报，次月首个交易日收盘调仓。过去 12 个月未超过 BIL 的资产转入 BIL。SPY 入选且月末 VIX 高于 SPY 最近 21 个日对数收益的样本标准差乘以 √252 时，用 PUT 替代组合的 20 个百分点。两个波动率量纲统一为年化百分数。此差异只代表筛选假说，不能证明波动率被高估。

基础配置为 SPY 60%、GLD 20%、IEF 20%。另列全仓 SPY、短债 BIL、始终持有 PUT、按同一信号持有 PUT 或 BIL。固定篮子每月再平衡。2018 年起是预先确定的后段历史对照，既有市场历史已知，不能视为真实向前交易。2026 单独列示至 12 月 18 日。早期为 2008 年 6 月至 2017 年底，2007 年 5 月起的数据只用于预热。

查看第一轮结果后追加的探索包括波动调仓、低仓位组合和相应对照。波动调仓按 min(1, 10% / 过去 63 日固定篮子年化波动) 缩放基础配置，余额放入 BIL。波动调仓的 PUT 版在波动信号成立时替代风险篮子的 20 个百分点，不额外要求趋势。低仓位组合按 SPY、GLD、IEF、BIL 分配 30%、10%、10%、50%，与 30% SPY 及 70% BIL 比较。这些结果只能用于提出假设。

## 数据和局限

- 四只 ETF 通过 yfinance 读取 Yahoo 复权收盘价。PUT 和 VIX 来自 [Cboe PUT 数据](https://cdn.cboe.com/api/global/us_indices/daily_prices/PUT_History.csv) 和 [Cboe VIX 数据](https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv)。只用美国股票交易日，缺价主动失败。可能存在短时收盘时间差，信号在下个交易日执行。
- [Cboe PUT 方法概览](https://cdn.cboe.com/resources/indices/factsheet/CboeGlobalIndices_PUT-Index.pdf) 使用短期国债抵押卖出 SPX 看跌期权，指数含抵押资产回报。组合相应减少 SPY 权重，不重复计入抵押资金。PUT 是假想指数，不能直接成交，切换时未完全模拟月内期权换仓、整数合约或流动性。其结果不等于 V1 牛市看跌价差表现。参见 [VIX 定义](https://www.cboe.com/tradable_products/vix/faqs) 与 [时间序列动量研究](https://www.aqr.com/insights/research/journal-article/time-series-momentum)。
- 各账户起始 10,000 美元，可持有碎股，单边按成交额 5 个基点估算，双向换仓分别收费，持有 PUT 每月额外扣 10 个基点。压力测试两种费率一起乘三。未计税、换汇和最终变现成本。分段展示按期初归一化，保留过往持仓。按日净值计算各段峰谷回撤，图形采用月末抽样。数据和成分选择有事后偏差，未基于全市场自动选取，不能推断未来收益。
