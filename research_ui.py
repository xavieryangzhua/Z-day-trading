"""Research presentation only; execution and versioned research files stay separate."""
import pandas as pd
import streamlit as st
import store
import engine
import ui_data
from risk_metrics import display as risk_display

profit_counts = ui_data.profit_counts
RISK_COLUMN_CONFIG = {k: st.column_config.NumberColumn(format="%.2f%%") for k in
    ("历史最大单笔回撤", "平均单笔最大回撤", "最大单笔浮亏", "平均单笔浮亏", "盈利单最大浮亏", "盈利单平均收益", "亏损单平均收益")}
RISK_COLUMN_CONFIG.update({
    '历史最大单笔回撤': st.column_config.NumberColumn('最大回撤 (%)', width=110, format='%.2f%%',
        help='历史最大单笔回撤：每笔持仓从净值高点回落的最大比例，再取所有交易的最大值。'),
    '平均单笔最大回撤': st.column_config.NumberColumn('平均回撤 (%)', width=110, format='%.2f%%',
        help='各笔最大回撤的算术平均，包含盈利、亏损及持平交易。'),
})
DETAIL_COLUMNS = {"平均单笔浮亏", "盈利单最大浮亏", "盈利单平均收益", "亏损单平均收益", "盈利笔数"}


def result_table(table, **kwargs):
    if not st.session_state.get('research_more_columns', False):
        table = table.drop(columns=[c for c in DETAIL_COLUMNS if c in table.columns])
    config = kwargs.setdefault('column_config', {})
    for column, width in {'排名':45,'股票':65,'买入想法':200,'卖出方法':120,
                          '平均净收益率':100,'胜率':65,'笔数':55,'交易次数':65}.items():
        if column in table.columns:
            if column in config:
                config[column]={**config[column],'width':width}
            else:
                config[column]=st.column_config.Column(width=width)
    for column in table.columns:
        if '($)' in column:
            config[column] = st.column_config.NumberColumn(format='%.2f')
    st.dataframe(table, **kwargs)


def render(page):
    st.title(page)
    if not (store.HOME / 'ideas.json').exists():
        st.info('尚未建立想法库。初始化后可编辑和查看研究结果。')
        if st.button('初始化想法库'):
            store.initialize()
            st.rerun()
        return
    if page in ('结果', '排名', '个股排名'):
        st.caption('历史研究 · 合成期权模型 · 非真实期权成交收益')
        st.checkbox('显示全部风险列', key='research_more_columns')
        st.caption('最大回撤、平均回撤均为单笔持仓高点回撤百分比；悬停列标题可查看口径。')
    progress_file=store.HOME/'rebuild_20261030.json'
    if progress_file.exists():
        import json
        try:
            progress=json.loads(progress_file.read_text())
            if progress['state'] in ('running','waiting_data'):
                st.caption(f"全部回测进行中 · {progress['detail']}")
            elif progress['state']=='failed':st.warning(f"回测暂停：{progress['detail']}")
        except (ValueError,KeyError):pass
    items = ui_data.ideas()
    research_code_hash = store.digest(engine.code_snapshot())
    buys = [x for x in items if x["kind"] == "buy"]
    sells = [x for x in items if x["kind"] == "sell"]

    if page in ("结果","排名","个股排名"):
        with st.expander("研究口径与退出规则"):
            st.caption("普通历史研究：仅按所选卖出方法退出；固定持有5／10／30分钟不叠加Paper止盈止损，仅临近当天收盘时提前退出。")
            st.caption("当根涨0.05%／前三根涨0.1%／最开始两根阳线：指定条件失败后，才以期权报价±25%兜底。Paper参数独立可调。")

    if page == "想法":
        kind_label = st.radio("想法类型", ["买入想法", "卖出方法"], horizontal=True, label_visibility="collapsed")
        kind = "buy" if kind_label == "买入想法" else "sell"
        choices = [x for x in items if x["kind"] == kind]
        lookup = {x["id"]: x for x in choices}
        selected = st.selectbox("选择想法", ["new", *lookup],
                                format_func=lambda key: "＋ 新建" if key == "new" else lookup[key]["name"])
        item = lookup.get(selected)
        with st.form(f"edit_{selected}_{item['updated_at'] if item else 'new'}", clear_on_submit=False):
            name = st.text_input("名称", value=item["name"] if item else "", max_chars=120)
            description = st.text_area("规则说明", value=item["description"] if item else "", height=300)
            reset = st.checkbox("标记为待重新实现") if item else False
            if st.form_submit_button("保存", type="primary"):
                try:
                    store.save(kind, name, description, selected if item else None, reset,
                               expected_updated_at=item["updated_at"] if item else None)
                    st.session_state["notice"] = "已保存。修改描述后会等待重新实现。"
                    st.rerun()
                except ValueError as exc:
                    st.error(str(exc))
        if st.session_state.get("notice"):
            st.success(st.session_state.pop("notice"))
        if item:
            st.caption(f"版本 {item['version']} · {'已实现' if item['realize'] else '待实现'}")

    elif page == "想法库":
        st.dataframe(
            pd.DataFrame([
                {"名称": x["name"],
                 "类型": "买入" if x["kind"] == "buy" else "卖出",
                 "状态": "已实现" if x["realize"] else "待实现"}
                for x in items
            ], columns=["名称", "类型", "状态"]),
            hide_index=True, width="stretch",
        )

    elif page == "个股排名":
        import equities
        st.caption("2025/10/23—2026/10/22 · 251个交易日 · IBKR正常交易时段1分钟数据")
        symbol = st.selectbox("股票", ["全部", *equities.SYMBOLS])
        minimum = st.number_input("最少交易笔数", min_value=0, value=0, step=1)
        rows = ui_data.ranking_rows(items, equities.SYMBOLS if symbol == "全部" else (symbol,))
        if rows:
            table = pd.DataFrame(rows)
            if symbol != "全部":
                table = table[table["股票"] == symbol]
            table = table[table["笔数"] >= minimum]
            table = table.sort_values("平均净收益率", ascending=False, kind="stable", na_position="last").reset_index(drop=True)
            table.insert(0, "排名", range(1, len(table)+1))
            result_table(table, hide_index=True, width="stretch", height=600,
                         column_config={"平均净收益率": st.column_config.NumberColumn(format="%.2f%%"),
                                        "胜率": st.column_config.NumberColumn(format="%.1f%%"), **RISK_COLUMN_CONFIG})
            st.caption(r"平均单笔净收益排序 · 合成平值0DTE完整重定价 · 前20日历史波动率估算 · 往返费\$2；非真实期权收益。")
            st.caption("指标从数据起点预热；半日市在实际收盘退出。0笔不代表收益为0。")
        else:
            st.info("暂无有效个股结果，需完成回测；修改规则或数据后需重新运行。")

    elif page == "排名":
        st.caption("合成平值0DTE · HV20完整重定价 · 前21个交易日预热 · 往返费2美元 · 按各自卖出规则退出 · 非真实期权收益")
        st.subheader("SPY")
        rows = []
        ranking_source = None
        names = {x["id"]: x["name"] for x in sells}
        spy_runs, _, _, excluded = ui_data.research_data()
        run_lookup = {r['idea_id']: r for r in spy_runs}
        for buy in buys:
            run = run_lookup.get(buy['id'])
            if run:
                run['summary'] = [s for s in run['summary'] if ('SPY', buy['id'], s['sell_id']) not in excluded]
            if not (run and buy["realize"] and all(x["realize"] for x in sells)
                    and run["engine_hash"] == research_code_hash and run["signature"] == store.signature(buy, sells)):
                continue
            ranking_source = run["source"]
            wins = profit_counts(run)
            for result in run["summary"]:
                rows.append({"买入想法": buy["name"],
                                 "卖出方法": names.get(result["sell_id"], result["name"]),
                                 "平均净收益率": result["mean_return"] * 100 if result["mean_return"] is not None else None,
                                 "胜率": wins[result["sell_id"]] / result["trades"] * 100 if result["trades"] else None,
                                 "盈利笔数": wins[result["sell_id"]],
                                 "笔数": result["trades"], **risk_display(result)})
        if rows:
            if ranking_source and ranking_source.get("start"):
                venue = "IBKR正常交易时段" if ranking_source.get("whatToShow") == "TRADES" else "Nasdaq 单一场所行情"
                st.caption(f"SPY · {ranking_source['start'][:10]} — {ranking_source['end'][:10]} · {venue}")
            table = pd.DataFrame(rows).sort_values("平均净收益率", ascending=False, kind="stable", na_position="last").reset_index(drop=True)
            table.insert(0, "排名", range(1, len(table) + 1))
            result_table(table, hide_index=True, width="stretch", height=600,
                         column_config={"平均净收益率": st.column_config.NumberColumn(format="%.2f%%"),
                                        "胜率": st.column_config.NumberColumn(format="%.1f%%"), **RISK_COLUMN_CONFIG})
            st.caption("按平均单笔净收益排序。胜率 = 扣除损耗及手续费后盈利的笔数 ÷ 总笔数；持平不算盈利。")
        else:
            st.info("暂无符合当前版本和筛选条件的排名，请查看想法库及回测进度。")

        import equities
        for ranked_symbol in ("QQQ", "SPX"):
            st.subheader(ranked_symbol)
            if ranked_symbol == "SPX":
                st.warning("SPX使用合成平值0DTE模型及历史波动率；未使用真实期权报价、上市行权价或结算价。")
            qqq_rows = ui_data.ranking_rows(items, symbols=(ranked_symbol,))
            if qqq_rows:
                st.caption("2025-10-23 — 2026-10-22 · IBKR正常交易时段1分钟数据")
                qqq_table = pd.DataFrame(qqq_rows).drop(columns=["股票"] + ([] if ranked_symbol=="SPX" else ["状态"]))
                qqq_table = qqq_table.sort_values("平均净收益率", ascending=False, kind="stable", na_position="last").reset_index(drop=True)
                qqq_table.insert(0, "排名", range(1, len(qqq_table) + 1))
                result_table(qqq_table, hide_index=True, width="stretch", height=600,
                             column_config={"平均净收益率": st.column_config.NumberColumn(format="%.2f%%"),
                                            "胜率": st.column_config.NumberColumn(format="%.1f%%"), **RISK_COLUMN_CONFIG})
                st.caption("同一费用模型；平均单笔净收益，不是真实期权报价。SPX无成交量，VWAP类规则不适用。" if ranked_symbol=="SPX" else "同一组买入与卖出规则、同一费用模型；显示平均单笔净收益，不是真实期权报价。")
            else:
                st.info(f"{ranked_symbol} 暂无符合当前版本和筛选条件的结果。")

    else:
        if not buys:
            st.info("先在「想法」中保存一个买入想法。")
            st.stop()
        lookup = {x["id"]: x for x in buys}
        selected = st.selectbox("买入想法", list(lookup), format_func=lambda key: lookup[key]["name"])
        buy = lookup[selected]
        with st.expander("买入规则"):
            st.text(buy["description"])
        if (buy.get('implementation') or {}).get('type')=='rsi11_ladder':
            import layered_research
            rows=ui_data.layered_rows()
            if rows:result_table(pd.DataFrame(rows),hide_index=True,width='stretch',column_config={k:st.column_config.NumberColumn(format='%.2f%%') for k in ('胜率','平均单张净收益率','账户净收益率','账户最大回撤','最大单张浮亏')})
            else:st.info('RSI分批策略待回测。')
            st.caption('每个标的独立模拟$3,000账户；每档每轮1张；分别固定持有5／10／30分钟；无统一止盈止损；分钟收盘估值。')
            st.stop()
        if (buy.get('implementation') or {}).get('type')=='spx_first_round_touch':
            st.info('此想法使用SPX指数，结果在「排名」页的SPX区域。')
            st.stop()
        run = ui_data.latest(selected)
        fresh = run and run["engine_hash"] == research_code_hash and buy["realize"] and all(x["realize"] for x in sells) and run["signature"] == store.signature(buy, sells)
        if not run:
            st.info("这个想法尚无回测结果。请到「想法库」查看状态。")
        elif not fresh:
            st.info("想法或卖出方法已更新，等待重新实现和回测。")
            with st.expander("上一版本结果"):
                st.caption(ui_data.previous_description(run["id"]))
                wins = profit_counts(run)
                historical = pd.DataFrame([{"卖出方法": x["name"],
                    "平均净收益率": None if x["mean_return"] is None else x["mean_return"] * 100,
                    "胜率": wins[x["sell_id"]] / x["trades"] * 100 if x["trades"] else None,
                    "盈利笔数": wins[x["sell_id"]], "交易次数": x["trades"], **risk_display(x)} for x in run["summary"]])
                result_table(historical, hide_index=True, column_config={
                    "平均净收益率": st.column_config.NumberColumn(format="%.2f%%"),
                    "胜率": st.column_config.NumberColumn(format="%.1f%%"), **RISK_COLUMN_CONFIG})
        elif not run['summary']:
            st.info('已完成回测；该想法在SPY的全部组合均未通过当前收益率/胜率筛选。其他标的分别判断。')
        else:
            source = run["source"]
            venue = "IBKR正常交易时段" if source.get("whatToShow") == "TRADES" else "Nasdaq 单一场所行情"
            st.caption(f"SPY · 1 分钟 · {source['start'][:10]} — {source['end'][:10]} · {venue}")
            names = {x["id"]: x["name"] for x in sells}
            wins = profit_counts(run)
            table = pd.DataFrame([{"卖出方法": names.get(x["sell_id"], x["name"]),
                                   "平均净收益率": None if x["mean_return"] is None else x["mean_return"] * 100,
                                   "胜率": wins[x["sell_id"]] / x["trades"] * 100 if x["trades"] else None,
                                   "盈利笔数": wins[x["sell_id"]],
                                   "交易次数": x["trades"], **risk_display(x)} for x in run["summary"]])
            result_table(table, hide_index=True, width="stretch", column_config={
                "平均净收益率": st.column_config.NumberColumn(format="%.2f%%"),
                "胜率": st.column_config.NumberColumn(format="%.1f%%"), **RISK_COLUMN_CONFIG})
            st.caption("BSM完整重定价 · 按各自卖出规则退出 · 前20日历史波动率 · 动态入场权利金 · 往返费2美元 · 前21个交易日仅用于预热")

    if page in ('结果','排名','个股排名'):
        with st.expander('收益与风险指标说明'):
            st.caption('风险统计包含全部盈利、亏损与持平交易，使用持仓每分钟收盘的合成期权估值，含往返手续费。单笔回撤=(此前持仓净值高点−当前净清算价值)/此前高点，初始高点为买入权利金；历史最大单笔回撤取所有交易的最大值，平均单笔最大回撤为各笔最大回撤的算术平均。单笔浮亏则相对入场成本计算，两者不同。累计净损益最大回撤($)仍是每次1张的累计净损益曲线高点下降额，不是账户回撤百分比。分钟内更深波动未观测；计入手续费后，小额权利金的回撤或浮亏可能超过100%。')
    if page in ('排名','个股排名') and st.checkbox('查看 RSI 分批账户研究', key='show_layered_'+page):
        import layered_research
        ladder=ui_data.layered_rows()
        if ladder:
            st.write('**RSI分批模拟 · 分别持有5／10／30分钟 · 无统一止盈止损**')
            result_table(pd.DataFrame(ladder),hide_index=True,width='stretch',column_config={k:st.column_config.NumberColumn(format='%.2f%%') for k in ('胜率','平均单张净收益率','账户净收益率','账户最大回撤','最大单张浮亏')})
            st.caption('每个标的独立$3,000账户，现金不足不买；这张表的回撤按实际账户权益计算，与上方单张组合的美元回撤口径不同。合成预算选约，SPY/QQQ每张上限$200，其他上限$400；ATM超过预算则求模型价外行权价，否则买较便宜ATM。不是历史上市期权报价。')
