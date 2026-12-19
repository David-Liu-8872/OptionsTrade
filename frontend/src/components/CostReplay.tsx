import { useState } from 'react';
import replay from '../cost-replay.json';

const labels = {
  'mixed/blend_cost': '均衡 · 对手价',
  'mixed/trend_cost': '趋势 · 对手价',
  'mixed/blend': '均衡 · 常规',
  'mixed/trend': '趋势 · 常规',
  natural: 'V1 同期 · 对手价',
  control: 'V1 同期 · 常规',
};
type Book = keyof typeof labels;
const scenarios = ['original','instant_only','no_cap','15','20','25','30','35','40','50','60'] as const;
function scenario(key: string) {
  if (key === 'original') return '原始模拟';
  if (key === 'instant_only') return '仅排除即止损';
  if (key === 'no_cap') return '加冷却与日限';
  return key + '%';
}

export function CostReplay() {
  const [book, setBook] = useState<Book>('mixed/blend_cost');
  const data = replay.books[book];
  return <section className="mx-4 mb-4 rounded-xl border border-slate-700 bg-slate-950/60 p-4">
    <div className="flex flex-wrap items-center justify-between gap-3">
      <h4 className="text-sm font-semibold text-white">历史回放 · 成本上限与回撤</h4>
      <select aria-label="选择历史回放账户" value={book} onChange={e => setBook(e.target.value as Book)}
        className="rounded-lg border border-slate-600 bg-slate-900 p-2 text-xs text-sky-200">
        {(Object.keys(labels) as Book[]).map(key => <option key={key} value={key}>{labels[key]}</option>)}
      </select>
    </div>
    <p className="my-2 text-xs leading-5 text-slate-400">{data.start.slice(0,16)} → {data.end.slice(0,16)} ET · {data.samples} 次快照 · 本金 $10,000</p>
    <div className="overflow-x-auto">
      <table className="w-full min-w-[590px] text-right text-xs tabular-nums text-slate-300">
        <thead className="text-slate-400"><tr>
          {['规则 / 上限','开仓','已平','已实现 $','浮动 $','总盈亏 $','最大回撤','缺价轮数'].map((label,i) =>
            <th key={label} className={i ? 'px-2 py-2' : 'text-left'}>{label}</th>)}
        </tr></thead>
        <tbody>{scenarios.map(key => {
          const r = data.rows[key];
          return <tr key={key} className={['20','30'].includes(key) ? 'bg-sky-400/10 text-sky-200' : 'border-t border-slate-800'}>
            <td className="text-left">{scenario(key)}</td>
            <td className="p-2">{r.entries}</td><td className="p-2">{r.closed}</td>
            <td className="p-2">{r.realized.toFixed(2)}</td><td className="p-2">{r.floating.toFixed(2)}</td>
            <td className={`p-2 font-bold ${r.pnl < 0 ? 'text-rose-300' : r.pnl > 0 ? 'text-emerald-300' : ''}`}>
              {r.entries ? r.pnl.toFixed(2) : '空仓'}</td>
            <td className="p-2">{r.entries ? r.max_dd_pct.toFixed(2)+'%' : '—'}</td>
            <td className="p-2">{r.stale}</td>
          </tr>;
        })}</tbody>
      </table>
    </div>
    <p className="mt-3 text-[11px] leading-5 text-slate-400">
      固定历史样本。百分比行均启用即止损过滤、冷却和日亏限额。仅筛选当时实际模拟开出的仓位，沿用原退出和估值，未模拟被跳过的替代机会。
      缺价快照不更新回撤，可能低估风险。空仓表示无样本。V1 同期组的宽度与选单规则不同。
    </p>
  </section>;
}
