import { useMemo, useState } from 'react';
import type * as echarts from 'echarts';
import {
  Activity,
  Award,
  CalendarClock,
  CheckCircle2,
  Cloud,
  FlaskConical,
  Play,
  RotateCcw,
  ShieldCheck,
  TrendingUp,
} from 'lucide-react';
import type { ShadowLabBoard, SimPortfolioState } from '../types/options';
import { PullbackStudy } from './PullbackStudy';
import { AllocationStudy } from './AllocationStudy';
import { CostReplay } from './CostReplay';
import { EChartBox } from './EChartBox';

interface AutoSimLabViewProps {
  simState: SimPortfolioState | null;
  shadowLab: ShadowLabBoard | null;
  isStaticMode: boolean;
  runningCycle: boolean;
  onRunCycle: (markOnly?: boolean) => void;
  onReset: () => void;
}

const nyPartsFmt = new Intl.DateTimeFormat('en-CA', {
  timeZone: 'America/New_York',
  year: 'numeric',
  month: '2-digit',
  day: '2-digit',
  hour: '2-digit',
  minute: '2-digit',
  second: '2-digit',
  hourCycle: 'h23',
});

const auPartsFmt = new Intl.DateTimeFormat('en-CA', {
  timeZone: 'Australia/Sydney',
  year: 'numeric',
  month: '2-digit',
  day: '2-digit',
  hour: '2-digit',
  minute: '2-digit',
  second: '2-digit',
  timeZoneName: 'short',
  hourCycle: 'h23',
});

/**
 * Convert a wall-clock "YYYY-MM-DD HH:MM:SS" string in America/New_York
 * into Australia/Sydney wall-clock strings (handles US & AU DST automatically).
 */
function formatEtToAustralia(etStr: string): {
  shortAu: string; // e.g. "11-25 04:13"
  fullAu: string; // e.g. "2026-11-25 04:13:51 AEDT"
} {
  const m = etStr.trim().match(/^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})(?::(\d{2}))?/);
  if (!m) {
    return { shortAu: etStr.slice(5, 16), fullAu: etStr };
  }
  const [, yr, mo, da, hr, mi, sc = '00'] = m;
  const targetWallUtc = Date.UTC(+yr, +mo - 1, +da, +hr, +mi, +sc);

  const getNyWallUtc = (epochMs: number) => {
    const map: Record<string, string> = {};
    for (const p of nyPartsFmt.formatToParts(new Date(epochMs))) {
      if (p.type !== 'literal') map[p.type] = p.value;
    }
    return Date.UTC(+map.year, +map.month - 1, +map.day, +map.hour, +map.minute, +map.second);
  };

  // Refine UTC instant from NY wall-clock offset
  let utcMs = targetWallUtc - (getNyWallUtc(targetWallUtc) - targetWallUtc);
  utcMs -= getNyWallUtc(utcMs) - targetWallUtc;

  const auMap: Record<string, string> = {};
  for (const p of auPartsFmt.formatToParts(new Date(utcMs))) {
    if (p.type !== 'literal') auMap[p.type] = p.value;
  }
  const tzLabel = auMap.timeZoneName || 'AET';
  return {
    shortAu: `${auMap.month}-${auMap.day} ${auMap.hour}:${auMap.minute}`,
    fullAu: `${auMap.year}-${auMap.month}-${auMap.day} ${auMap.hour}:${auMap.minute}:${auMap.second} (${tzLabel})`,
  };
}

export function AutoSimLabView({
  simState,
  shadowLab: originalBoard,
  isStaticMode,
  runningCycle,
  onRunCycle,
  onReset,
}: AutoSimLabViewProps) {
  const [panel, setPanel] = useState<'guards' | 'mixed' | 'original'>('guards');
  const mixed = panel !== 'original';
  const shadowLab = panel === 'original' ? originalBoard : originalBoard?.[panel];
  const shadowChartOption = useMemo<echarts.EChartsCoreOption>(() => {
    if (!shadowLab || shadowLab.variants.length === 0) return {};
    const rows = [...shadowLab.variants].sort((a, b) => (a.rank ?? 999) - (b.rank ?? 999));
    const labels = rows.map(r => shadowLab.window === 'guards'
      ? (r.variant_id.startsWith('blend') ? '均' : '趋') + (r.variant_id.includes('_cost') ? '对手' : '常规') + (r.guarded ? (r.max_friction_pct ?? 20) + '%' : '对照')
      : shadowLab.window === 'mixed' ? r.variant_label.split(' · ')[0] + (r.variant_id.endsWith('_cost') ? ' / 对手价' : '') : r.variant_id);
    const returns = rows.map((r) => r.rank == null ? null : r.return_pct);
    const colors = rows.map((r) =>
      r.is_live_book ? '#34d399' : r.return_pct >= 0 ? '#38bdf8' : '#fb7185'
    );
    return {
      backgroundColor: 'transparent',
      grid: { left: 48, right: 16, top: 28, bottom: 56 },
      tooltip: {
        trigger: 'axis',
        backgroundColor: 'rgba(15, 23, 42, 0.96)',
        borderColor: '#334155',
        textStyle: { color: '#f1f5f9', fontSize: 12 },
        formatter: (params: unknown) => {
          const items = Array.isArray(params) ? params : [];
          if (items.length === 0) return '';
          const idx = (items[0] as { dataIndex?: number }).dataIndex ?? 0;
          const r = rows[idx];
          if (!r) return '';
          return [
            `<b>${r.variant_label}</b>`,
            `收益 ${r.return_pct >= 0 ? '+' : ''}${r.return_pct.toFixed(2)}%`,
            `净值 $${r.equity.toLocaleString('en-US', { minimumFractionDigits: 2 })}`,
            `战绩 ${r.wins}胜/${r.losses}负 · 在途 ${r.open}`,
            `TP ${r.knobs.take_profit_pct}% · DTE≤${r.knobs.dte_exit_threshold} · SL ${r.knobs.stop_loss_mult}x`,
          ].join('<br/>');
        },
      },
      xAxis: {
        type: 'category',
        data: labels,
        axisLabel: { color: '#94a3b8', fontSize: 10, rotate: 28 },
        axisLine: { lineStyle: { color: '#334155' } },
      },
      yAxis: {
        type: 'value',
        name: '收益 %',
        nameTextStyle: { color: '#64748b', fontSize: 10 },
        axisLabel: { color: '#94a3b8', fontSize: 10, formatter: '{value}%' },
        splitLine: { lineStyle: { color: '#1e293b' } },
      },
      series: [
        {
          type: 'bar',
          data: returns.map((v, i) => ({
            value: v,
            itemStyle: { color: colors[i], borderRadius: [4, 4, 0, 0] },
          })),
          barMaxWidth: 36,
          label: {
            show: true,
            position: 'top',
            color: '#cbd5e1',
            fontSize: 10,
            formatter: (p: { value?: number }) =>
              `${(p.value ?? 0) >= 0 ? '+' : ''}${(p.value ?? 0).toFixed(1)}%`,
          },
        },
      ],
    };
  }, [shadowLab]);

  const equityChartOption = useMemo<echarts.EChartsCoreOption>(() => {
    if (!simState || simState.equity_curve.length === 0) return {};
    const pts = simState.equity_curve;
    const auMeta = pts.map((p) => formatEtToAustralia(p.timestamp));
    const labels = pts.map((p, idx) => {
      const topEt = idx === 0 ? `${p.date.slice(5)} 起步 ET` : `${p.timestamp.slice(5, 16)} ET`;
      return `{et|${topEt}}\n{au|澳 ${auMeta[idx].shortAu}}`;
    });
    const eqValues = pts.map((p) => ['unknown', 'stale'].includes(p.quality ?? '') ? null : p.total_equity);
    const spyValues = pts.map((p) => p.spy_benchmark_equity);

    return {
      backgroundColor: 'transparent',
      grid: { left: 62, right: 28, top: 60, bottom: 54 },
      legend: {
        top: 4,
        right: 10,
        textStyle: { color: '#cbd5e1', fontSize: 11 },
      },
      tooltip: {
        trigger: 'axis',
        backgroundColor: 'rgba(15, 23, 42, 0.96)',
        borderColor: '#334155',
        textStyle: { color: '#f1f5f9', fontSize: 12 },
        formatter: (params: unknown) => {
          const items = Array.isArray(params) ? params : [];
          if (items.length === 0) return '';
          const idx = (items[0] as { dataIndex?: number }).dataIndex ?? 0;
          const pt = pts[idx];
          const au = auMeta[idx];
          const rows = items
            .map((it) => {
              const item = it as { marker?: string; seriesName?: string; value?: number };
              const val =
                typeof item.value === 'number'
                  ? `$${item.value.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`
                  : '';
              return `<div style="display:flex;justify-content:space-between;gap:16px;margin-top:4px;">
                <span>${item.marker || ''}${item.seriesName || ''}</span>
                <b style="color:#fff;">${val}</b>
              </div>`;
            })
            .join('');
          return `<div style="font-variant-numeric:tabular-nums;">
            <div style="font-weight:700;color:#e2e8f0;">🇺🇸 美东：${pt.timestamp} ET</div>
            <div style="font-size:11px;color:#38bdf8;margin-bottom:6px;">🇦🇺 澳洲：${au.fullAu}</div>
            ${pt.quality === 'reconstructed' ? '历史估算' : pt.quality === 'stale' ? '缺价，净值待核' : pt.quality === 'unknown' ? '缺少历史证据' : ''}
            ${rows}
          </div>`;
        },
      },
      xAxis: {
        type: 'category',
        data: labels,
        axisLabel: {
          color: '#cbd5e1',
          fontSize: 10,
          lineHeight: 15,
          margin: 10,
          rich: {
            et: { color: '#cbd5e1', fontSize: 10.5, fontWeight: 600, lineHeight: 15 },
            au: { color: '#38bdf8', fontSize: 10, lineHeight: 14 },
          },
        },
        splitLine: { show: false },
      },
      yAxis: {
        type: 'value',
        scale: true,
        name: '账户净值 ($)',
        nameTextStyle: { color: '#94a3b8', fontSize: 11 },
        splitLine: { lineStyle: { color: 'rgba(51,65,85,0.35)', type: 'dashed' } },
        axisLabel: { color: '#94a3b8', fontSize: 11, formatter: '${value}' },
      },
      series: [
        {
          name: 'V1 模拟净值',
          type: 'line',
          smooth: 0.25,
          symbolSize: 7,
          lineStyle: { width: 3, color: '#10b981' },
          itemStyle: { color: '#10b981' },
          areaStyle: { color: 'rgba(16, 185, 129, 0.12)' },
          data: eqValues,
        },
        {
          name: '100% SPY',
          type: 'line',
          smooth: 0.25,
          symbolSize: 5,
          lineStyle: { width: 2, type: 'dashed', color: '#38bdf8' },
          itemStyle: { color: '#38bdf8' },
          data: spyValues,
        },
        ...[.8, .3].map((weight,i) => ({
          name: `${weight*100}% SPY`,
          type: 'line' as const,
          showSymbol: false,
          color: i ? '#fbbf24' : '#c4b5fd',
          lineStyle: {width: 1.5, type: 'dotted' as const},
          data: spyValues.map(v => Number((simState.config.initial_capital*(1-weight)+v*weight).toFixed(2))),
        })),
      ],
    };
  }, [simState]);

  if (!simState) {
    return (
      <div className="rounded-2xl border border-slate-800 bg-slate-900/65 p-12 text-center text-sm text-slate-400">
        正在加载 30 天全自动模拟账户数据...
      </div>
    );
  }

  const report = originalBoard?.diagnostics?.asof === simState.last_updated_at ? originalBoard?.diagnostics : null;
  const excessPct = (simState.total_return_pct - simState.spy_return_pct).toFixed(2);

  return (
    <div className="space-y-4">
      {/* Top Cloud / Cron Status Banner */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-emerald-500/30 bg-gradient-to-r from-emerald-500/10 via-slate-900/80 to-indigo-500/10 p-4">
        <div className="space-y-1">
          <div className="flex flex-wrap items-center gap-2">
            <Cloud className="h-4 w-4 text-emerald-400" />
            <h2 className="text-sm font-bold text-white">
              30天无人值守全自动模拟实验室（GitHub Actions 免费云跑批就绪）
            </h2>
            <span className="rounded-full border border-emerald-500/40 bg-emerald-500/15 px-2 py-0.5 text-[11px] font-medium text-emerald-300">
              已运行第 {simState.days_running} 天 · 累计巡检 {simState.total_runs} 次
            </span>
            {isStaticMode && (
              <span className="rounded-full border border-sky-500/40 bg-sky-500/15 px-2 py-0.5 text-[11px] text-sky-300">
                GitHub Pages 云端报表视图
              </span>
            )}
          </div>
          <p className="text-xs text-slate-300">
            美股盘中计划每 30 分钟巡检。Yahoo 报价可能延迟，成交价为模拟值。有效报价下，净利达 {simState.config.take_profit_pct}% 止盈，剩余 ≤{simState.config.dte_exit_threshold} 天离场。
            买回成本达毛权利金 {simState.config.stop_loss_mult} 倍时检查止损，牛市看跌价差仍虚值 ≥3% 时仅提示风险。
          </p>
          <p className="mt-2 text-xs text-amber-300">
            {simState.open_positions.filter(p => !p.marks_reliable).length > 0 && '存在待核持仓，净值沿用上次估值，暂停开仓。'}
            {!!simState.missing_symbols?.length && ' 本轮缺行情 ' + simState.missing_symbols.join('、')}
          </p>
        </div>

        {!isStaticMode && (
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              disabled={runningCycle}
              onClick={() => onRunCycle(false)}
              className="flex items-center gap-1.5 rounded-xl bg-emerald-500 px-3.5 py-2 text-xs font-bold text-slate-950 shadow-lg shadow-emerald-500/20 hover:brightness-110 disabled:opacity-50 transition cursor-pointer"
            >
              <Play className="h-3.5 w-3.5 fill-current" />
              <span>
                {runningCycle ? '正在扫描盘口与盯市...' : '立即执行一次自动巡检 & 建仓'}
              </span>
            </button>

            <button
              type="button"
              disabled={runningCycle}
              onClick={onReset}
              title="清空并重置 $10,000 模拟挑战"
              className="flex items-center gap-1 rounded-xl border border-slate-700 bg-slate-900 px-3 py-2 text-xs text-slate-300 hover:border-rose-500/50 hover:text-rose-300 disabled:opacity-50 cursor-pointer"
            >
              <RotateCcw className="h-3.5 w-3.5" />
              <span>重置账本</span>
            </button>
          </div>
        )}
      </div>

      {/* 6 Core KPI Cards */}
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-6 tabular-nums">
        <div className="rounded-2xl border border-slate-800/90 bg-slate-900/70 p-3.5">
          <div className="text-xs text-slate-400">模拟账户总净值</div>
          <div className="mt-1 text-xl font-extrabold text-white">
            ${simState.total_equity.toLocaleString('en-US', { minimumFractionDigits: 2 })}
          </div>
          <div
            className={`mt-0.5 text-xs font-semibold ${
              simState.total_return_dollars >= 0 ? 'text-emerald-400' : 'text-rose-400'
            }`}
          >
            {simState.total_return_dollars >= 0 ? '+' : ''}$
            {simState.total_return_dollars.toFixed(2)} ({simState.total_return_pct >= 0 ? '+' : ''}
            {simState.total_return_pct}%)
          </div>
        </div>

        <div className="rounded-2xl border border-slate-800/90 bg-slate-900/70 p-3.5">
          <div className="text-xs text-slate-400">对比同期 SPY 基准</div>
          <div className="mt-1 text-xl font-extrabold text-sky-300">
            {simState.spy_return_pct >= 0 ? '+' : ''}
            {simState.spy_return_pct}%
          </div>
          <div className="mt-0.5 text-xs text-slate-400">
            较全仓 SPY{' '}
            <b className={Number(excessPct) >= 0 ? 'text-emerald-400' : 'text-amber-300'}>
              {Number(excessPct) >= 0 ? '+' : ''}
              {excessPct} 个百分点
            </b>
          </div>
        </div>

        <div className="rounded-2xl border border-slate-800/90 bg-slate-900/70 p-3.5">
          <div className="text-xs text-slate-400">已实现落袋 / 在途浮盈</div>
          <div className="mt-1 text-lg font-bold text-emerald-400">
            {simState.realized_pnl_cum >= 0 ? '+' : ''}${simState.realized_pnl_cum.toFixed(2)}
          </div>
          <div className="mt-0.5 text-xs text-slate-400">
            在途盯市:{' '}
            <span className={simState.unrealized_pnl >= 0 ? 'text-emerald-300' : 'text-rose-300'}>
              {simState.unrealized_pnl >= 0 ? '+' : ''}${simState.unrealized_pnl.toFixed(2)}
            </span>
          </div>
        </div>

        <div className="rounded-2xl border border-slate-800/90 bg-slate-900/70 p-3.5">
          <div className="text-xs text-slate-400">有效模拟平仓胜率</div>
          <div className="mt-1 text-xl font-extrabold text-amber-300">
            {simState.win_count + simState.loss_count > 0
              ? `${simState.win_rate_pct}%`
              : '待平仓结案'}
          </div>
          <div className="mt-0.5 text-xs text-slate-400">
            {simState.win_count} 胜 / {simState.loss_count} 负 (在途 {simState.open_positions.length} 笔)
          </div>
        </div>

        <div className="rounded-2xl border border-slate-800/90 bg-slate-900/70 p-3.5">
          <div className="text-xs text-slate-400">最大净值回撤</div>
          <div className="mt-1 text-xl font-extrabold text-rose-300">
            -{simState.max_drawdown_pct.toFixed(2)}%
          </div>
          <div className="mt-0.5 text-xs text-slate-400">
            起始本金 ${simState.config.initial_capital.toLocaleString()}
          </div>
        </div>

        <div className="rounded-2xl border border-slate-800/90 bg-slate-900/70 p-3.5">
          <div className="text-xs text-slate-400">担保金仓位水位</div>
          <div className="mt-1 text-xl font-extrabold text-indigo-300">
            {simState.utilization_pct}%
          </div>
          <div className="mt-1.5 h-1.5 w-full overflow-hidden rounded-full bg-slate-800">
            <div
              className="h-full bg-indigo-400"
              style={{ width: `${Math.min(100, simState.utilization_pct)}%` }}
            />
          </div>
          <div className="mt-1 text-[10px] text-slate-500">
            占用 ${simState.collateral_locked.toLocaleString()} (风控上限 {simState.config.max_total_utilization_pct}%)
          </div>
        </div>
      </div>

      {/* Equity Curve + Config Side-by-Side */}
      <div className="grid grid-cols-1 gap-4 xl:grid-cols-12">
        <div className="rounded-2xl border border-slate-800/90 bg-slate-900/65 p-4 xl:col-span-8">
          <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <TrendingUp className="h-4 w-4 text-emerald-400" />
              <h3 className="text-sm font-semibold text-white">
                V1 净值与不同 SPY 持仓比例
              </h3>
            </div>
            <div className="flex flex-wrap items-center gap-2 text-xs tabular-nums">
              <span className="text-slate-400">
                美东：{simState.last_updated_at.slice(5, 16)} ET
              </span>
              <span className="rounded-md border border-sky-500/30 bg-sky-500/10 px-2 py-0.5 text-[11px] text-sky-300">
                澳洲：{formatEtToAustralia(simState.last_updated_at).fullAu.slice(5)}
              </span>
            </div>
          </div>
          <EChartBox option={equityChartOption} height="295px" />
          <p className="text-[11px] text-slate-400">各基准按起始比例买入并持有，剩余现金不计息，SPY 不含分红。比例不代表等风险。</p>
          {report && <>
            <div className="mt-3 grid grid-cols-2 gap-2 sm:grid-cols-5">
              {[
                ['相关系数', report.stats.corr], ['Beta', report.stats.beta],
                ['日 Alpha', report.stats.alpha == null ? null : report.stats.alpha+'%'],
                ['日夏普', report.stats.sharpe],
                ['SPY 跌日均收益', report.stats.down_avg == null ? null : report.stats.down_avg+'%'],
              ].map(([title,value]) => <div key={title} className="rounded-lg bg-slate-950/65 p-2">
                <div className="text-[11px] text-slate-400">{title}</div>
                <div className="mt-1 text-sm font-semibold tabular-nums text-sky-200">{value ?? '—'}</div>
              </div>)}
            </div>
            <p className="mt-2 text-[11px] text-slate-400">有效日收益 {report.stats.n} 组 · SPY 下跌 {report.stats.down_days} 天。含历史重建值，日 Alpha 为回归截距，日夏普未年化，无风险利率按零计。样本少时仅供观察。</p>
          </>}
        </div>

        <div className="flex flex-col justify-between rounded-2xl border border-slate-800/90 bg-slate-900/65 p-4 xl:col-span-4">
          <div>
            <div className="flex items-center gap-2 border-b border-slate-800 pb-2.5">
              <ShieldCheck className="h-4 w-4 text-orange-400" />
              <h3 className="text-sm font-semibold text-white">
                自动化风控引擎纪律参数
              </h3>
            </div>
            <ul className="mt-3 space-y-2 text-xs text-slate-300">
              <li className="flex justify-between">
                <span className="text-slate-400">准入安全评级门槛：</span>
                <b className="text-emerald-300">≥ {simState.config.min_safety_score} 分 (B+ / A 级)</b>
              </li>
              <li className="flex justify-between">
                <span className="text-slate-400">最多同时持仓标的数：</span>
                <b>{simState.config.max_open_positions} 个不重复标的</b>
              </li>
              <li className="flex justify-between">
                <span className="text-slate-400">单笔最大担保金占用：</span>
                <b>${simState.config.max_collateral_per_trade.toLocaleString()}</b>
              </li>
              <li className="flex justify-between">
                <span className="text-slate-400">账户总仓位硬上限：</span>
                <b>≤ {simState.config.max_total_utilization_pct}% (留足 40% 现金)</b>
              </li>
              <li className="flex justify-between">
                <span className="text-slate-400">模拟开平仓成本：</span>
                <b className="text-amber-300">$0.68/腿规费 + 盘口滑点惩罚</b>
              </li>
            </ul>
          </div>

          <div className="mt-4 rounded-xl border border-slate-800 bg-slate-950/70 p-3 text-[11px] text-slate-400 leading-relaxed">
            <b className="text-slate-200">持仓合约最大亏损合计（不含额外费用） ${simState.open_positions.reduce((sum,p) => sum+p.max_loss_dollars,0).toFixed(2)}</b>
            <br />
            历史曲线按留存的两腿估值重建。缺少完整盘口，无法核实过去的模拟成交。开平仓均估计手续费和滑点，时间流逝不保证盈利。
          </div>
        </div>
      </div>

      {report && <details className="rounded-2xl border border-slate-800 bg-slate-900/65 p-4">
        <summary className="cursor-pointer text-sm font-semibold text-slate-100">V1 每笔盈亏拆解 · 方向、时间、波动率和成本（美元）</summary>
        <p className="my-3 text-xs leading-5 text-slate-400">按开仓与最新有效盘口中间价，用 Black-Scholes 依次改变标的价格、时间和隐含波动率。结果受计算顺序和模型假设影响，成本项含费用、模拟滑点和舍入。缺少盘口或无法估算时留空。</p>
        <div className="max-h-80 overflow-auto">
          <table className="w-full min-w-[620px] text-right text-xs tabular-nums">
            <thead className="sticky top-0 bg-slate-900 text-slate-400"><tr>
              {['标的','开仓 ET','状态','方向','时间','隐波','成本','净额'].map(t => <th className="p-2" key={t}>{t}</th>)}
            </tr></thead>
            <tbody>{report.positions.map(p => <tr key={p.id} className="border-t border-slate-800">
              <td className="p-2 font-semibold text-white">{p.symbol}</td>
              <td>{p.opened.slice(5,16)}</td><td>{p.status === 'OPEN' ? '持有' : '已平'}</td>
              {[p.parts?.spot,p.parts?.time,p.parts?.vol,p.parts?.cost,p.pnl].map((v,i) =>
                <td key={i} className={v == null ? 'text-slate-600' : v < 0 ? 'text-rose-300' : 'text-emerald-300'}>{v?.toFixed(2) ?? '—'}</td>)}
            </tr>)}</tbody>
          </table>
        </div>
      </details>}

      <PullbackStudy />
      <AllocationStudy />

      {/* Shadow Lab Leaderboard */}
      <div className="rounded-2xl border border-violet-500/25 bg-gradient-to-br from-violet-500/5 via-slate-900/70 to-slate-900/70 overflow-hidden">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 px-4 py-3">
          <div className="flex items-center gap-2">
            <FlaskConical className="h-4 w-4 text-violet-300" />
            <h3 className="text-sm font-semibold text-white">影子实验室排行榜</h3>
            <span className="rounded-full border border-violet-500/35 bg-violet-500/15 px-2 py-0.5 text-[11px] text-violet-200">
              独立模拟 · 同期对照
            </span>
          </div>
          <span className="text-[11px] text-slate-400">
            {shadowLab?.generated_at_et
              ? `更新 ${shadowLab.generated_at_et.slice(5, 16)} ET`
              : '等待下一次云端巡检写入影子数据'}
          </span>
        </div>

        <div className="flex flex-wrap items-center gap-2 px-4 py-3">
          {(['guards','mixed','original'] as const).map((value) => (
            <button key={String(value)} type="button" aria-pressed={panel === value}
              onClick={() => setPanel(value)}
              className={`cursor-pointer rounded-lg px-3 py-2 text-xs font-medium ${panel === value
                ? 'bg-violet-500/20 text-violet-200 ring-1 ring-violet-400/50'
                : 'text-slate-400 hover:bg-slate-800'}`}>
              {value === 'guards' ? '开仓风控 · 10 组' : value === 'mixed' ? '方向与组合 · 8 组' : '原策略与参数 · 13 组'}
            </button>
          ))}
          <span className="text-[11px] text-slate-400">各面板按独立起点比较 · 同期 SPY {shadowLab?.variants[0]?.spy_return_pct?.toFixed(2) ?? '—'}%</span>
        </div>
        {panel === 'guards' && <div className="mx-4 mb-2 rounded-lg border border-violet-400/20 bg-violet-500/5 p-3 text-xs leading-5 text-violet-100">
          各组共用起点和报价。过滤组排除按对手价立即触发止损或往返成本超限的候选，默认上限为毛权利金的 20%，对手价另测 30%。止损后暂停该标的 2 个完整交易日，连续止损暂停 5 个。日亏 2% 暂停新仓。
          拦截按候选检查次数累计，可能重复。空仓不代表盈利。
        </div>}
        {mixed && <div className="px-4 pb-3 text-xs leading-6 text-slate-400">
          <b className="text-slate-200">新仓风险上限</b> 单笔 2% · 合计 10% · 每个到期周最多 2 笔。均衡组优先补足较少的策略，每类最多 2 笔。
          趋势组根据各标的 50 日和 200 日均线选方向，靠近 50 日均线时考虑铁鹰，信号不明确时空仓。
          <br />对手价组按卖出取买价、买入取卖价独立模拟，可能选择不同合约。先观察 30 天，再比较每笔净收益、最大回撤和成交成本。
        </div>}
        {panel === 'guards' && <div className="grid gap-2 px-4 pb-3 sm:grid-cols-2 xl:grid-cols-4">
          {(['blend','blend_cost','trend','trend_cost'] as const).map(key => {
            const base = shadowLab?.variants.find(r => r.variant_id === key + '_base');
            const safe = shadowLab?.variants.find(r => r.variant_id === key + '_safe');
            const alt = shadowLab?.variants.find(r => r.variant_id === key + '_cap30');
            const gap = safe?.rank && base?.rank ? safe.return_pct - base.return_pct : null;
            return <div key={key} className="rounded-xl border border-slate-800 bg-slate-950/50 p-3 text-xs">
              <div className="text-slate-300">{key.startsWith('blend') ? '均衡' : '趋势'} · {key.endsWith('cost') ? '对手价' : '常规成交'}</div>
              <div className="my-1 text-sm font-semibold tabular-nums text-violet-200">
                {gap == null ? '等待同步报价' : `20% − 对照 ${gap >= 0 ? '+' : ''}${gap.toFixed(2)} 个百分点`}
              </div>
              <div className="text-slate-400">累计开仓 · 20% {safe?.entries_accepted ?? '—'} / 对照 {base?.entries_accepted ?? '—'}</div>
              {alt && <div className="mt-1 text-sky-300">30% · 开仓 {alt.entries_accepted} 笔 · {alt.rank && safe?.rank ? '较 20% 差值 ' + (alt.return_pct-safe.return_pct).toFixed(2) + ' 个百分点' : '待核'}</div>}
            </div>;
          })}
        </div>}
        {panel === 'guards' && <CostReplay />}
        {shadowLab && shadowLab.variants.length > 0 ? (
          <div className="grid grid-cols-1 gap-0 xl:grid-cols-12">
            <div className="border-b border-slate-800 p-4 xl:col-span-4 xl:border-b-0 xl:border-r">
              <EChartBox option={shadowChartOption} height="260px" />
              <p className="mt-2 text-[11px] leading-relaxed text-slate-500">
                起始 {shadowLab.variants[0].started_at} ET · 第 {shadowLab.variants[0].days_running} 天 · {shadowLab.note}
              </p>
            </div>
            <div className="overflow-x-auto xl:col-span-8">
              <table className="w-full text-left text-xs tabular-nums">
                <thead className="bg-slate-950/80 text-[11px] text-slate-400 border-b border-slate-800">
                  <tr>
                    <th className="py-2.5 pl-4 pr-2">#</th>
                    <th className="px-2 py-2.5">组别</th>
                    <th className="px-2 py-2.5 text-right">净值</th>
                    <th className="px-2 py-2.5 text-right">收益</th>
                    <th className="px-2 py-2.5 text-right">胜/负</th>
                    <th className="px-2 py-2.5 text-right">在途</th>
                    <th className="px-2 py-2.5 text-right">回撤</th>
                    <th className="px-2 py-2.5">参数摘要</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800/60">
                  {shadowLab.variants.map((row) => (
                    <tr
                      key={row.variant_id}
                      className={row.is_live_book ? 'bg-emerald-500/5' : 'hover:bg-slate-800/30'}
                    >
                      <td className="py-2.5 pl-4 pr-2 text-slate-400">{row.rank ?? '—'}</td>
                      <td className="px-2 py-2.5">
                        <div className="font-medium text-slate-100">
                          {row.is_live_book ? 'V1 Baseline' : row.variant_label}
                        </div>
                        <div className="text-[10px] text-slate-500">{row.variant_id} · 风险占初始资金 {row.risk_pct}%</div>
                        <div className="text-[10px] text-slate-400">占用 {row.utilization_pct}% · 模拟开仓 / 候选复核 {row.entries_accepted} / {row.entry_checks}</div>
                        {mixed && <div className="mt-1 flex max-w-64 flex-wrap gap-1">
                          {row.holdings?.map(h => (
                            <span key={h.symbol} className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] text-slate-300">
                              {h.symbol} {h.strategy === 'iron_condor' ? '中性' : h.strategy === 'bear_call_spread' ? '偏空' : '偏多'} · {h.expiration.slice(5)}
                            </span>
                          ))}
                        </div>}
                        {mixed && row.variant_id !== 'reserve' && (
                          <div className="mt-1 text-[10px] text-slate-400">
                            已实现 ${row.realized_pnl.toFixed(2)} · 浮动 ${row.unrealized_pnl.toFixed(2)}
                            {row.closed_real < 100 && ' · 样本积累中'}
                          </div>
                        )}
                        {row.guarded && <div className="mt-1 text-[11px] text-amber-200">
                          拦截 · 即止损 {row.blocked_entries?.instant_stop ?? 0} · 成本 {row.blocked_entries?.friction ?? 0} · 冷却 {row.blocked_entries?.cooldown ?? 0} · 日限 {row.blocked_entries?.day_limit ?? 0}
                          {row.paused_today && <div>当日暂停开仓</div>}
                          {Object.entries(row.cooldown_until ?? {}).map(([symbol,day]) => <div key={symbol}>{symbol} 于 {day} ET 恢复</div>)}
                        </div>}
                        {row.stats && <div className="mt-1 text-[10px] text-slate-400">日样本 {row.stats.n} · Beta {row.stats.beta ?? '—'} · 相关 {row.stats.corr ?? '—'} · 日夏普 {row.stats.sharpe ?? '—'} · 日 Alpha {row.stats.alpha == null ? '—' : row.stats.alpha+'%'}</div>}
                        {!!row.stale && <span className="text-amber-300">待核 {row.stale} 笔</span>}
                      </td>
                      <td className="px-2 py-2.5 text-right text-slate-200">
                        ${row.equity.toLocaleString('en-US', { minimumFractionDigits: 2 })}
                      </td>
                      <td
                        className={`px-2 py-2.5 text-right font-semibold ${
                          row.return_pct >= 0 ? 'text-emerald-400' : 'text-rose-400'
                        }`}
                      >
                        {row.return_pct >= 0 ? '+' : ''}
                        {row.return_pct.toFixed(2)}%
                      </td>
                      <td className="px-2 py-2.5 text-right text-slate-300">
                        {row.wins}/{row.losses}
                        <span className="ml-1 text-[10px] text-slate-500">
                          ({row.closed_real}笔)
                        </span>
                      </td>
                      <td className="px-2 py-2.5 text-right text-slate-300">{row.open}</td>
                      <td className="px-2 py-2.5 text-right text-rose-300/90">
                        -{row.max_drawdown_pct.toFixed(2)}%
                      </td>
                      <td className="px-2 py-2.5 text-[10px] text-slate-400">
                        TP{row.knobs.take_profit_pct}% · ≤{row.knobs.dte_exit_threshold}DTE · SL
                        {row.knobs.stop_loss_mult}x · {mixed ? '价差 $2' : row.knobs.risk_level}
                        {mixed && <div className="mt-1 text-slate-300">
                          每笔净额 {row.average_net == null ? '—' : '$' + row.average_net.toFixed(2)} · 最差 {row.worst_trade == null ? '—' : '$' + row.worst_trade.toFixed(2)}
                        </div>}
                        {row.knobs.only_uptrend ? ' · 仅上涨' : ''}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        ) : (
          <div className="px-4 py-8 text-center text-xs text-slate-500">
            等待可开仓的美股盘中巡检，首次有效快照将启动 {panel === 'guards' ? 10 : mixed ? 8 : 13} 组同期模拟。
          </div>
        )}
      </div>

      {/* Open Positions Table */}
      <div className="rounded-2xl border border-slate-800/90 bg-slate-900/65 overflow-hidden">
        <div className="flex items-center justify-between border-b border-slate-800 px-4 py-3">
          <div className="flex items-center gap-2">
            <Activity className="h-4 w-4 text-emerald-400" />
            <h3 className="text-sm font-semibold text-white">
              当前在途模拟持仓 ({simState.open_positions.length} / {simState.config.max_open_positions})
            </h3>
          </div>
          <span className="text-xs text-slate-400">
            按最近一次有效双边报价估算买回成本
          </span>
        </div>

        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs tabular-nums">
            <thead className="bg-slate-950/80 text-[11px] text-slate-400 border-b border-slate-800">
              <tr>
                <th className="py-2.5 pl-4 pr-2">标的 / 评级</th>
                <th className="px-2 py-2.5">策略与行权腿</th>
                <th className="px-2 py-2.5">到期 (剩余DTE)</th>
                <th className="px-2 py-2.5 text-right">入场价 → 现价</th>
                <th className="px-2 py-2.5 text-right">盈亏平衡点</th>
                <th className="px-2 py-2.5 text-right">开仓净收权利金</th>
                <th className="px-2 py-2.5 text-right">当前买回平仓成本</th>
                <th className="px-2 py-2.5 text-right">净浮盈 (50%止盈进度)</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/60">
              {simState.open_positions.map((pos) => {
                const progressTo50 = Math.max(
                  0,
                  Math.min(100, (pos.pnl_pct_of_credit / simState.config.take_profit_pct) * 100)
                );
                return (
                  <tr key={pos.pos_id} className="hover:bg-slate-800/40">
                    <td className="py-3 pl-4 pr-2">
                      <div className="flex items-center gap-1.5">
                        <span className="font-bold text-white">{pos.symbol}</span>
                        <span className="rounded bg-emerald-500/15 px-1.5 py-0.5 text-[10px] font-bold text-emerald-300">
                          {pos.safety_grade_at_entry}
                        </span>
                      </div>
                      {(!pos.marks_reliable || pos.pending_exit) && (
                        <div className="text-xs text-amber-300">
                          {pos.mark_issue || (pos.pending_exit === 'OTM_STOP_REVIEW' ? '已越止损线，虚值保护中' : pos.pending_exit ? '等待离场' : '估值待核')}
                          {!pos.marks_reliable && pos.last_valid_at && <div>上次有效 {pos.last_valid_at} ET</div>}
                        </div>
                      )}
                      <div className="text-[10px] text-slate-400">
                        理论到期胜率 {pos.pop_at_entry}%
                      </div>
                    </td>
                    <td className="px-2 py-3">
                      <div className="font-medium text-slate-200">
                        {pos.strategy_label}
                      </div>
                      <div className="font-mono text-[10px] text-slate-400">
                        卖 ${pos.short_strike}
                        {pos.long_strike ? ` / 买 $${pos.long_strike}` : ''} · 担保 $
                        {pos.collateral_required}
                      </div>
                    </td>
                    <td className="px-2 py-3">
                      <div className="text-slate-200">{pos.expiration}</div>
                      <div className="text-[10px] text-sky-300">
                        剩 {pos.current_dte} 天 (≤21天离场)
                      </div>
                    </td>
                    <td className="px-2 py-3 text-right text-slate-200">
                      ${pos.spot_at_entry} → <b>${pos.current_spot}</b>
                    </td>
                    <td className="px-2 py-3 text-right text-amber-300">
                      ${pos.breakeven_price}
                    </td>
                    <td className="px-2 py-3 text-right font-semibold text-emerald-300">
                      +${pos.entry_net_credit_dollars.toFixed(2)}
                    </td>
                    <td className="px-2 py-3 text-right text-slate-300">
                      -${pos.current_close_debit_dollars.toFixed(2)}
                    </td>
                    <td className="py-3 pl-2 pr-4 text-right">
                      <div
                        className={`font-bold ${
                          pos.net_pnl_dollars >= 0 ? 'text-emerald-400' : 'text-rose-400'
                        }`}
                      >
                        {pos.net_pnl_dollars >= 0 ? '+' : ''}$
                        {pos.net_pnl_dollars.toFixed(2)} ({pos.pnl_pct_of_credit}%)
                      </div>
                      <div className="ml-auto mt-1 h-1.5 w-24 overflow-hidden rounded-full bg-slate-800">
                        <div
                          className="h-full bg-emerald-400"
                          style={{ width: `${progressTo50}%` }}
                        />
                      </div>
                    </td>
                  </tr>
                );
              })}
              {simState.open_positions.length === 0 && (
                <tr>
                  <td colSpan={8} className="py-8 text-center text-slate-400">
                    暂无在途模拟持仓
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>

      {/* Bottom Grid: Closed Audit Table + Activity Log */}
      <div className="grid grid-cols-1 gap-4 xl:grid-cols-12">
        {/* Closed Positions */}
        <div className="rounded-2xl border border-slate-800/90 bg-slate-900/65 p-4 xl:col-span-7">
          <div className="mb-3 flex items-center gap-2">
            <Award className="h-4 w-4 text-amber-400" />
            <h3 className="text-sm font-semibold text-white">
              历史记录（有效 {simState.closed_positions.filter(p => p.exit_reason !== 'DATA_QUALITY_VOID').length} · 作废 {simState.closed_positions.filter(p => p.exit_reason === 'DATA_QUALITY_VOID').length}）
            </h3>
          </div>
          {simState.closed_positions.length === 0 ? (
            <div className="rounded-xl border border-dashed border-slate-800 py-10 text-center text-xs text-slate-400">
              目前持仓仍在收租孵化中。当任意持仓达到 50% 止盈、剩余 ≤21 天或触发风控线时，将自动结案并记录在此。
            </div>
          ) : (
            <div className="max-h-64 space-y-2 overflow-y-auto tabular-nums">
              {simState.closed_positions.map((cp) => (
                <div
                  key={cp.pos_id}
                  className="flex items-center justify-between rounded-xl border border-slate-800 bg-slate-950/70 p-3 text-xs"
                >
                  <div>
                    <div className="font-bold text-white">
                      {cp.symbol} · {cp.strategy_label} (${cp.short_strike}
                      {cp.long_strike ? `/$${cp.long_strike}` : ''})
                    </div>
                    <div className="mt-0.5 text-[11px] text-slate-400">
                      {cp.opened_at.slice(0, 10)} → {cp.closed_at?.slice(0, 10)} ·{' '}
                      <span className="text-sky-300">{cp.exit_reason_label}</span>
                    </div>
                  </div>
                  <div
                    className={`text-sm font-extrabold ${
                      cp.net_pnl_dollars >= 0 ? 'text-emerald-400' : 'text-rose-400'
                    }`}
                  >
                    {cp.exit_reason === 'DATA_QUALITY_VOID' ? '作废 · 不计盈亏' : (cp.net_pnl_dollars >= 0 ? '+$' : '-$') + Math.abs(cp.net_pnl_dollars).toFixed(2)}
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>

        {/* Activity Timeline */}
        <div className="rounded-2xl border border-slate-800/90 bg-slate-900/65 p-4 xl:col-span-5">
          <div className="mb-3 flex items-center gap-2">
            <CalendarClock className="h-4 w-4 text-sky-400" />
            <h3 className="text-sm font-semibold text-white">
              自动化机器人运行日志
            </h3>
          </div>
          <div className="max-h-64 space-y-2 overflow-y-auto pr-1 text-xs">
            {simState.activity_log.map((ev, i) => (
              <div
                key={i}
                className="rounded-lg border border-slate-800/80 bg-slate-950/60 p-2.5"
              >
                <div className="flex flex-wrap items-center justify-between gap-1 text-[10px] text-slate-400 tabular-nums">
                  <span className="inline-flex items-center gap-1 font-semibold text-emerald-300">
                    <CheckCircle2 className="h-3 w-3" />
                    [{ev.event_type}] {ev.symbol}
                  </span>
                  <span>
                    {ev.timestamp.slice(5, 16)} ET ·{' '}
                    <span className="text-sky-300">
                      澳 {formatEtToAustralia(ev.timestamp).shortAu}
                    </span>
                  </span>
                </div>
                <p className="mt-1 text-slate-300 leading-relaxed">{ev.summary}</p>
              </div>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}
