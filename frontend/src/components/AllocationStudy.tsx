import { useMemo, useState } from 'react';
import study from '../allocation-study.json';
import { EChartBox } from './EChartBox';

const labels = {
  spy:'全仓 SPY', static:'固定 60 / 20 / 20', sixty:'60% SPY + 40% BIL',
  trend:'趋势过滤', overlay:'趋势 + PUT', put:'持续 PUT', selective:'择时 PUT',
  bills:'短债 BIL', vol:'波动调仓', vol_put:'波动调仓 + PUT',
  half:'30 / 10 / 10 / 50', thirty:'30% SPY + 70% BIL',
};
type Model = keyof typeof labels;
const periods = {late:'2018–2025', early:'2008.06–2017', full:'2008.06–2025', ytd:'2026 至 12.18'};
type Period = keyof typeof periods;
const models = Object.keys(labels) as Model[];
const money = (v:number) => '$'+v.toLocaleString('en-US',{maximumFractionDigits:0});

export function AllocationStudy() {
  const [period,setPeriod] = useState<Period>('late');
  const [focus,setFocus] = useState<Model>('overlay');
  const chart = useMemo(() => {
    const dates = Object.keys(study.rows.spy.monthly) as (keyof typeof study.rows.spy.monthly)[];
    const range = dates.filter(d => period === 'ytd' ? d >= '2026' :
      period === 'early' ? d < '2018' : d < '2026' && (period === 'full' || d >= '2018'));
    const prior = dates[dates.indexOf(range[0])-1];
    const base: Model = focus === 'overlay' ? 'trend' : focus === 'vol_put' ? 'vol' :
      focus === 'half' ? 'thirty' : focus === 'static' ? 'sixty' : 'static';
    return {
      grid:{left:65,top:40,right:24,bottom:32},
      legend:{top:0,type:'scroll',textStyle:{color:'#cbd5e1'}},
      tooltip:{trigger:'axis',valueFormatter:(v:number)=>money(v)},
      xAxis:{type:'category',data:['起点',...range],axisLabel:{color:'#94a3b8'}},
      yAxis:{type:'value',scale:true,axisLabel:{color:'#94a3b8'},splitLine:{lineStyle:{color:'#273449'}}},
      series:[...new Set<Model>([focus,base,'spy'])].map((k,i)=>{
        const points = study.rows[k].monthly;
        const start = prior ? points[prior] : 10000;
        return {name:labels[k],type:'line',showSymbol:false,color:['#34d399','#eab264','#60a5fa'][i],
          data:[10000,...range.map(d=>Math.round(points[d]*10000/start))]};
      }),
    };
  },[period,focus]);
  return <section className="rounded-2xl border border-slate-700 bg-slate-900/70 p-4 text-xs text-slate-300">
    <div className="flex flex-wrap items-center justify-between gap-3">
      <h3 className="text-sm font-semibold text-white">长期研究 · 卖 Put 能否改善组合？</h3>
      <div className="flex flex-wrap gap-1">{(Object.keys(periods) as Period[]).map(k=>
        <button key={k} type="button" aria-pressed={period===k} onClick={()=>setPeriod(k)}
          className={'cursor-pointer rounded-lg px-2 py-2 '+(period===k?'bg-sky-400/15 text-sky-200':'text-slate-400 hover:bg-slate-800')}>{periods[k]}</button>)}</div>
    </div>
    <p className="my-3 text-slate-400">历史模拟 · 独立于 V1 · 点击策略名称切换曲线。每段折算为 $10,000 起步，曲线用月末值，回撤按每日收盘计算。</p>
    <div className="grid items-center gap-4 xl:grid-cols-2">
      <div className="min-w-0"><EChartBox option={chart} height="285px"/>
        <p className="text-[11px] leading-5 text-slate-400">PUT 代表 Cboe 担保卖出 SPX 看跌期权指数，不能直接买入。当前模拟使用的个股或 ETF 双腿价差没有这么长的盘口历史。2026 年为截至 12 月 18 日的累计表现。</p>
      </div>
      <div className="overflow-x-auto"><table className="w-full min-w-[465px] text-right tabular-nums">
        <thead className="text-slate-400"><tr><th className="text-left">策略</th><th>{period==='ytd'?'区间':'年化'}</th><th>最大回撤</th><th>期末</th>{period==='late'&&<th>三倍成本年化</th>}</tr></thead>
        <tbody>{models.map(k=>{
          const row = study.rows[k][period];
          return <tr key={k} className={focus===k?'bg-emerald-400/10 text-emerald-200':'border-t border-slate-800'}>
            <td className="text-left"><button type="button" aria-pressed={focus===k} onClick={()=>setFocus(k)}
              className="cursor-pointer py-1.5 text-left hover:underline">{labels[k]}</button></td>
            <td>{('ret' in row?row.ret:row.cagr).toFixed(2)}%</td><td className="text-rose-300">{row.dd.toFixed(2)}%</td>
            <td>{money(row.end)}</td>{period==='late'&&<td>{study.rows[k].stress.cagr.toFixed(2)}%</td>}
          </tr>;
        })}</tbody>
      </table></div>
    </div>
    <details className="mt-3 text-slate-400 leading-6"><summary className="cursor-pointer text-sky-300">查看选仓、成交与回测假设</summary>
      <p>固定配置按 SPY、黄金 GLD、中期美债 IEF 分配 60%、20%、20%。趋势组每月将过去 12 个月未跑赢短债 BIL 的部分转入 BIL。趋势 + PUT 在 SPY 入选且 VIX 高于过去 21 日年化波动时，把 20 个百分点的 SPY 替换为 PUT。择时 PUT 仅在该条件下持有 PUT，其余时间持有 BIL。</p>
      <p>探索组按过去 63 日固定篮子波动调低仓位，目标年化波动 10%，最高满仓。增强版在 VIX 高于历史波动时替换风险篮子中的 20 个百分点。30 / 10 / 10 / 50 对应 SPY、GLD、IEF、BIL。</p>
      <p>月末计算信号，下月首个交易日收盘调仓。单边费用按成交额 0.05%，PUT 仓位每月另扣 0.10%，未计税费和汇率。数据来自 Yahoo 复权价和 Cboe 指数。历史检验含事后探索，未验证实盘成交。</p>
    </details>
  </section>;
}
