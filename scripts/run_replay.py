#!/usr/bin/env python3
"""Historical replay worker. Has no broker order path."""
import os
from pathlib import Path
import sys
import time
import traceback

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import store
import replay_store as book
import replay_data
from replay_control import code_snapshot, worker_lock
from replay_engine import Replay, Cancelled


def run(job_id):
    with worker_lock(blocking=True):
        job = book.job(job_id, details=True)
        if not job or job['status'] != 'queued':
            return
        events = []; trades = []; last_flush = time.monotonic(); checked = 0.; cancel = False
        def flush(daily=None):
            nonlocal last_flush
            if events or trades or daily:
                book.append(job_id, events, trades, daily)
                events.clear(); trades.clear(); last_flush = time.monotonic()
        def check_cancel():
            nonlocal checked, cancel
            if time.monotonic()-checked >= .5:
                cancel = book.cancelled(job_id); checked = time.monotonic()
            return cancel
        def progress(message):
            if check_cancel():
                raise Cancelled('用户取消了历史回放。')
            book.update(job_id, progress=message)
        def emit(event):
            events.append(event)
            if event['kind'] == 'progress':
                progress(f"{event['day']} · {event['minute']}/{event['minutes']} 分钟")
            if len(events) >= 500 or time.monotonic()-last_flush >= 2:
                flush()
        try:
            if check_cancel():
                raise Cancelled('用户取消了历史回放。')
            code = code_snapshot()
            if store.digest(code) != job['snapshot']['code_hash']:
                raise ValueError('代码已更新，请重新提交回放以冻结同一版本。')
            config = job['config']
            book.update(job_id, status='running', progress='冻结当前有效组合')
            combos = replay_data.candidates(config['symbols'])
            snapshot = {**job['snapshot'], 'code': code, **replay_data.compact_combos(combos),
                'mode': 'hindsight_current_combinations', 'out_of_sample': False,
                'pricing': ('synthetic_range_HV20_BSM; assumed expiry each cash session, nearest within configured calendar days; no historical listed expirations; SPX model strike grid' if 'option_expiry' in config else ('synthetic_0DTE_HV20_BSM; SPX model strike grid, ATM first then up to 24 budget OTM calls; no verified historical chain, ticks, quotes, spread or latency'
                            if config.get('paper_rules_version') else 'synthetic_ATM_0DTE_HV20_BSM; no historical option quotes, spread or slippage')),
                'paper_rules_version': config.get('paper_rules_version'),
                'allow_spx_multiple_entries': config.get('allow_spx_multiple_entries',False),
                'option_price_caps': config.get('option_price_caps'),
                'spx_strike_step': config.get('spx_strike_step'),
                'option_expiry':config.get('option_expiry'),
                'margin_rule': 'user simulation policy: equity below USD2000 blocks new entries; not complete IBKR margin/PDT rules',
                'fee_per_contract_round_trip': 2, 'initial_cash': 3000,
                'execution_overrides': {
                    'stop_loss_exempt_fixed_minutes': config.get('stop_loss_exempt_fixed_minutes', []),
                    'symbol_quantity_caps': config.get('symbol_quantity_caps', {}),
                    'quantity_policy': config.get('quantity_policy', {}),
                    'use_specific_exits': config.get('use_specific_exits', True),
                    'execution_overrides': config.get('execution_overrides', {}),
                    'semantics': 'per-field priority: combination > buy idea > symbol > global; missing inherits, null exit disables; explicit scoped stop decisions override fixed-time global exemption; symbol caps remain final ceilings; cash and fees always constrain quantity'},
                'execution': 'closed-bar signals, next minute open; protection at observed minute opens/closes; no inferred intraminute path; flat 1 minute before cash close'}
            book.update(job_id, snapshot=snapshot)
            if config.get('allow_download'):
                replay_data.download_missing(config['symbols'], config['dates'], progress)
            data = {}; vol = {}; sources = {}
            for symbol in config['symbols']:
                progress(f'校验行情与指标预热 · {symbol}')
                data[symbol], vol[symbol], sources[symbol] = replay_data.load(symbol, config['dates'])
            snapshot['sources'] = sources
            book.update(job_id, snapshot=snapshot, progress='开始历史逐分钟回放')
            engine = Replay(config, combos, emit=emit, save_trade=trades.append, save_day=lambda day: flush(day), cancelled=check_cancel)
            result = engine.run(data, vol)
            flush()
            book.update(job_id, status='completed', summary=result, progress=f"已完成 {result['days']} 个交易日")
        except Cancelled as exc:
            flush()
            book.update(job_id, status='cancelled', error=str(exc), progress='已取消，已完成日期与部分日志保留')
        except Exception as exc:
            flush()
            book.update(job_id, status='failed', error=str(exc), progress='回放失败，未完成结果不计作完整回放')
            traceback.print_exc()


if __name__ == '__main__':
    if len(sys.argv) != 2:
        raise SystemExit('Usage: run_replay.py JOB_ID')
    try:
        os.nice(10)
    except OSError:
        # Some restricted environments prohibit changing process priority.
        # Thread limits still apply; lack of nice permission must not strand a job.
        pass
    run(sys.argv[1])
