import { useState } from 'react';
import results from '../pullback-study.json';

const windows = { test: '最终检验', validation: '验证', initial: '早期' };
const structures = { put: '卖 Put 价差 Δ0.20', call: '买 Call 价差', put35: '探索 · 卖 Put 价差 Δ0.35' };
const filters = { both: '趋势 + 回调 + 溢价', premium: '趋势 + 溢价', dip: '趋势 + 回调', trend: '仅趋势', always: '不限日期' };
const usd = (v: number) => v.toLocaleString('en-US', { style: 'currency', currency: 'USD' });
type Fund = keyof typeof results;
type Stage = keyof typeof windows;
type Structure = keyof typeof structures;
type Filter = keyof typeof filters;

export function PullbackStudy() {
  const [fund, setFund] = useState<Fund>('spy');
  const [stage, setStage] = useState<Stage>('test');
  const [structure, setStructure] = useState<Structure>('put');
  const [filter, setFilter] = useState<Filter>('both');
  const data = results[fund][stage];
  const row = (f: Filter) => data.rows[`${structure}_${f}` as const];
  const r = row(filter);
  const signal = data.signals[filter];
  const selectStyle = 'rounded-lg bg-slate-800 p-2 text-sky-200';
  return <section className="rounded-2xl border border-slate-700 bg-slate-900/70 p-4 text-xs text-slate-300">
    <div className="flex flex-wrap items-center justify-between gap-3">
      <h3 className="text-sm font-semibold text-white">历史期权链 · 回调与波动率溢价</h3>
      <span className="text-amber-300">未通过稳定性检验 · 仅研究</span>
    </div>
    <div className="my-3 flex flex-wrap gap-2">
      <select aria-label="基金" className={selectStyle} value={fund} onChange={e=>setFund(e.target.value as Fund)}>
        {Object.keys(results).map(k=><option key={k} value={k}>{k.toUpperCase()}</option>)}
      </select>
      <select aria-label="研究区间" className={selectStyle} value={stage} onChange={e=>setStage(e.target.value as Stage)}>
        {Object.entries(windows).map(([k,v])=><option key={k} value={k}>{v}</option>)}
      </select>
      <select aria-label="价差结构" className={selectStyle} value={structure} onChange={e=>setStructure(e.target.value as Structure)}>
        {Object.entries(structures).map(([k,v])=><option key={k} value={k}>{v}</option>)}
      </select>
    </div>
    <p className="mb-2 text-slate-400">{data.start} 至 {data.end} · 各组 $10,000 起步，最多持有一组。点击入场条件查看成本。</p>
    <div className="overflow-x-auto"><table className="w-full min-w-[680px] text-right tabular-nums">
      <thead className="text-slate-400"><tr><th className="text-left">入场条件</th><th>赢 / 平仓</th><th>净盈亏</th><th>最大回撤</th><th>20% 门槛</th><th>加滑点</th><th>去最佳年</th></tr></thead>
      <tbody>{(Object.keys(filters) as Filter[]).map(k=>{
        const v = row(k);
        return <tr key={k} className={filter===k?'bg-sky-400/10 text-sky-200':'border-t border-slate-800'}>
          <td className="text-left"><button type="button" className="cursor-pointer py-2 hover:underline" aria-pressed={filter===k} onClick={()=>setFilter(k)}>{filters[k]}</button></td>
          <td>{v.wins} / {v.n}</td><td className={v.pnl<0?'text-rose-300':'text-emerald-300'}>{usd(v.pnl)}</td>
          <td>{v.dd.toFixed(2)}%</td><td>{usd(v.tight)}</td><td>{usd(v.fixed_stress)}</td><td>{usd(v.without_best)}</td>
        </tr>;
      })}</tbody>
    </table></div>
    <p className="mt-3 rounded-lg bg-slate-950/60 p-3 leading-6 tabular-nums">
      {filters[filter]} · 已平仓中间价毛盈亏 {usd(r.mid)} − 买卖价差 {usd(r.crossing)} − 手续费 {usd(r.fees)} = 已实现 {usd(r.realized)}
      {r.open>0 && <> · 另有浮盈亏 {usd(r.unrealized)}</>}<br/>
      {signal.n} 个互不重叠的信号窗口，标的随后 10 个交易日平均收益 {signal.avg10 == null ? '未知' : signal.avg10+'%'}。
      延迟退出累计 {r.delayed} 个交易日，到期结算 {r.settled} 笔。
    </p>
    <details className="mt-3 leading-6 text-slate-400"><summary className="cursor-pointer text-sky-300">信号、报价与局限</summary>
      <p>收盘高于 200 日均线，较 20 日高点回调 2% 至 8%，对应波动率指数高于过去 21 日年化波动至少 2 个百分点。溢价为估算值。标的收益从下一收盘算起。</p>
      <p>次日收盘按对手价模拟成交，宽度 $2，每腿每次 $0.68。中间价仅用于分解成本。主测往返成本上限 30%，20% 列单独重跑，加滑点列按原交易每腿每次多付 $0.01。净盈亏含期末浮动，闲钱不计息。</p>
      <p>本段缺 {data.audit.missing.length} 天期权链。缺价或报价未通过校验时延迟退出并沿用上次估值，可能低估回撤。未模拟提前指派和盘中成交。最终期要求至少 100 笔平仓，验证期和最终期均需扣费、加滑点、去最佳年后盈利且回撤不超过 10%。</p>
    </details>
  </section>;
}
