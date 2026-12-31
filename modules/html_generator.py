import re
import os
import json
import importlib.util
from datetime import datetime, timezone, timedelta
from .utils import format_signed_num, format_pts_str
from .chart_generator import generate_svg_kline_chart


_WEEKDAY_ZH = ["一", "二", "三", "四", "五", "六", "日"]

# 台股代碼（4～6 碼數字，ETF 可帶一個英文字尾），與 assets/*-app.js 的 stockA() 同一套規則
_STOCK_CODE_RE = re.compile(r"^(\d{4,6}|\d{4,5}[A-Z])$")


def stock_link(item, inner):
    """個股代碼連到「個股策略分析」頁（新分頁開，保留本頁狀態）；舊紀錄沒有 code 欄位時從「2303聯電」字串取出"""
    code = str(item.get("code") or "")
    if not code:
        m = re.match(r"\d{4,6}[A-Z]?", str(item.get("stock") or ""))
        code = m.group(0) if m else ""
    if not _STOCK_CODE_RE.match(code):
        return inner
    return (f'<a href="./stock.html?id={code}" target="_blank" rel="noopener" title="開啟 {code} 個股策略分析" '
            f'class="underline decoration-dotted decoration-1 underline-offset-2 hover:text-indigo-600 hover:decoration-solid">{inner}</a>')


def _fmt_md(date_str):
    """ '2026/10/30' → '10/30(五)' """
    d = datetime.strptime(date_str, "%Y/%m/%d")
    return f"{d.month}/{d.day}({_WEEKDAY_ZH[d.weekday()]})"


def night_session_label(rec):
    """
    該筆預測的來源夜盤時段說明。期交所將週五（或休市前一晚）夜盤歸屬到下一個交易日，
    因此 11/02(一) 的預測資料其實來自 10/30(五) 15:00 ~ 10/31(六) 05:00 的夜盤，需明確標示；
    中間隔著平日休市也標出來（12/28(一) 用 12/24(四) 晚上那盤，中間 12/25(五) 休市）。
    """
    prev = rec.get("prev_date")
    if not prev:
        return ""
    status = str(rec.get("verify_status", ""))
    if status.startswith("休市"):
        return "休市，沒有日盤"
    if str(rec.get("night_price_change", "NA")) != "NA":
        start = datetime.strptime(prev, "%Y/%m/%d")
        end = start + timedelta(days=1)
        label = f"來源夜盤：{_fmt_md(prev)} 15:00 → {_fmt_md(end.strftime('%Y/%m/%d'))} 05:00"
        # 夜盤開盤日到預測日之間的平日都是休市（prev_date 是前一個交易日）
        target = datetime.strptime(rec["date"], "%Y/%m/%d") if rec.get("date") else start
        gap = [start + timedelta(days=i) for i in range(1, (target - start).days)]
        gap = [d for d in gap if d.weekday() < 5]
        if len(gap) > 2:
            label += f"（中間休市 {len(gap)} 個平日）"
        elif gap:
            label += f"（中間 {'、'.join(_fmt_md(d.strftime('%Y/%m/%d')) for d in gap)} 休市）"
        return label
    if status.startswith("無夜盤"):
        return f"{_fmt_md(prev)} 晚上沒有夜盤"
    if "休市" in str(rec.get("forecast_desc", "")):          # v14 以前的舊紀錄
        return f"{_fmt_md(prev)} 休市，無夜盤"
    return f"{_fmt_md(prev)} 夜盤資料尚未取得"


def verify_status_display(rec):
    """ 回傳 (徽章文字, 補充說明)；尚未驗證的最新預測改為顯示要等哪一天的日盤收盤 """
    status = rec.get("verify_status", "NA")
    if status == "尚未驗證":
        return "⏳ 等待驗證", f"{_fmt_md(rec['date'])} 13:30 收盤後"
    return status, ""


# 國際休市參考卡（2026-11-26 加）：美國、日本、韓國、新加坡、中國大陸的國定假日 / 股市休市，給當沖當參考。
# 資料跟 monitor 儀表板同一份（scripts/day_trading/world_holidays.py）。建置時把前 10 天～後 120 天的表嵌進頁面，
# 「今天、昨晚美股、接下來 30 天」由瀏覽器依台灣日期算：頁面晚一點才重建、或隔天才打開也不會過期。
_WORLD_HOL_HTML = """
        <div class="bg-white rounded-xl shadow-sm p-5 border border-slate-200">
            <div class="flex flex-wrap items-center justify-between gap-2 mb-3">
                <h2 class="text-sm font-bold text-slate-800">🌐 國際休市參考：美國・日本・韓國・新加坡・中國大陸 <span id="wh-day" class="font-normal text-slate-500"></span></h2>
                <span class="text-xs text-slate-400">當沖參考（只顯示、未驗證）</span>
            </div>
            <div id="wh-now" class="grid grid-cols-1 md:grid-cols-3 gap-3 text-sm"></div>
            <div id="wh-next" class="mt-3 text-sm"></div>
            <p class="text-[11px] text-slate-400 mt-3">美股（NYSE）、日股（JPX）照交易所規則算；韓股（KRX）、新加坡（SGX）、陸股（上交所）逐年建表，名稱標「估計」的是交易所還沒正式公告。日韓新陸跟台股同一個白天交易；美股在台灣時間晚上交易，台股開盤前看的是「昨晚」那一場。</p>
        </div>
        <script>
        (function () {
            const D = __WORLD_HOL_DATA__;
            const WD = '日一二三四五六';
            const esc = s => String(s == null ? '' : s).replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]));
            const iso = d => d.toISOString().slice(0, 10);
            const add = (d, n) => { const x = new Date(d); x.setUTCDate(x.getUTCDate() + n); return x; };
            const md = s => (+s.slice(5, 7)) + '/' + (+s.slice(8, 10));
            const wkend = d => d.getUTCDay() === 0 || d.getUTCDay() === 6;
            let t = new Date(Date.now() + 8 * 3600e3);                       // 台灣日期；週末就看下週一
            t = new Date(Date.UTC(t.getUTCFullYear(), t.getUTCMonth(), t.getUTCDate()));
            const t0 = iso(t);
            while (wkend(t)) t = add(t, 1);
            const ti = iso(t), dl = ti === t0 ? '今天' : `${md(ti)}（${WD[t.getUTCDay()]}）`;
            let p = add(t, -1);
            while (wkend(p)) p = add(p, -1);
            const at = (s, cc) => D.entries.find(e => e.date === s && e.cc === cc && e.kind !== 'open');
            const st = e => e.kind === 'closed' ? '休市' : e.kind === 'half'
                ? (e.cc === 'US' ? `提早收盤（美東 ${esc(e.note)} = 台灣 ${esc(e.tw_close)}）` : `只開半天（${esc(e.note)} 收）`) : '股市照常';
            const box = (title, body, alert) => `<div class="rounded-lg border p-3 ${alert ? 'bg-amber-50 border-amber-200' : 'bg-slate-50 border-slate-200'}">`
                + `<div class="text-xs text-slate-500">${title}</div><div class="mt-1 font-semibold ${alert ? 'text-amber-800' : 'text-slate-700'}">${body}</div></div>`;
            const up = at(iso(p), 'US'), ut = at(ti, 'US');
            const asia = D.entries.filter(e => e.date === ti && e.cc !== 'US' && e.kind !== 'open');
            const pw = iso(add(t, -1)) === iso(p) ? '昨晚' : `${md(iso(p))}（${WD[p.getUTCDay()]}）晚上`;
            document.getElementById('wh-day').textContent = `· 台股 ${md(ti)}（${WD[t.getUTCDay()]}）`;
            document.getElementById('wh-now').innerHTML =
                box(`上一場美股（${pw}）`, up ? `${st(up)}（${esc(up.name)}）<div class="text-xs font-normal mt-1">${up.kind === 'closed' ? '開盤前沒有新的美股、台積電 ADR 方向可參考' : '只開半天、量小，方向參考性比較低'}</div>` : '正常交易', !!up)
                + box(`${dl}日本・韓國・新加坡・中國大陸`, asia.length ? asia.map(e => `${esc(e.market)}${st(e)}（${esc(e.name)}）`).join('<br>')
                    + '<div class="text-xs font-normal mt-1">區域連動與外資進出可能比較少</div>' : '都有開', asia.length > 0)
                + box(ti === t0 ? '今晚美股' : `${dl}晚上美股`, ut ? `${st(ut)}（${esc(ut.name)}）` : '正常交易', !!ut);
            const end = iso(add(t, 30));
            const nx = D.entries.filter(e => e.date > ti && e.date <= end);
            let h = `<div class="text-xs font-semibold text-slate-500 mb-1">接下來 30 天</div>`;
            h += nx.length ? `<div class="overflow-x-auto"><table class="w-full text-left text-slate-600"><tbody>` + nx.map(e =>
                `<tr class="border-t border-slate-100 ${e.kind === 'open' ? 'text-slate-400' : ''}"><td class="py-1.5 pr-3 whitespace-nowrap">${md(e.date)}（${esc(e.wd)}）</td>`
                + `<td class="py-1.5 pr-3 whitespace-nowrap"><span class="text-slate-400">${esc(e.country)}</span> ${esc(e.name)}</td>`
                + `<td class="py-1.5 ${e.kind === 'closed' ? 'text-red-600 font-medium' : e.kind === 'half' ? 'text-amber-700' : ''}">${e.kind === 'open' ? esc(e.note || '股市照常')
                    : e.kind === 'half' && e.cc === 'US' ? `美股提早收盤（台灣 ${esc(e.tw_close)} 收）` : esc(e.market) + st(e)}</td></tr>`).join('')
                + `</tbody></table></div>` : `<div class="text-slate-400">五個市場都沒有休市</div>`;
            if (D.missing && D.missing.length) h += `<div class="text-xs text-amber-700 mt-2">⚠ 還沒建休市表：${D.missing.map(esc).join('、')}（scripts/day_trading/world_holidays.py）</div>`;
            document.getElementById('wh-next').innerHTML = h;
        })();
        </script>
"""


def world_holidays_html(tw_now):
    """首頁的國際休市參考卡；讀不到 world_holidays.py 就整張略過（不影響其他區塊）。"""
    try:
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts", "day_trading", "world_holidays.py")
        spec = importlib.util.spec_from_file_location("world_holidays", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        today = tw_now.date()
        entries, missing = mod.calendar(today - timedelta(days=10), today + timedelta(days=120))
    except Exception as e:
        print(f"國際休市參考略過：{e}")
        return ""
    data = json.dumps({"entries": entries, "missing": missing}, ensure_ascii=False).replace("</", "<\\/")
    return _WORLD_HOL_HTML.replace("__WORLD_HOL_DATA__", data)


def generate_index_html(history_records, tw_kline_data, us_kline_data):
    latest_data = history_records[0]

    utc_now = datetime.now(timezone.utc)
    tw_now = utc_now + timedelta(hours=8)
    utc_time_str = utc_now.strftime('%Y/%m/%d %H:%M:%S')
    tw_time_str = tw_now.strftime('%Y/%m/%d %H:%M:%S')

    tw_kline_svg = generate_svg_kline_chart(tw_kline_data, "台股加權指數", vol_label="成交金額", vol_unit="億")
    us_kline_svg = generate_svg_kline_chart(us_kline_data, "美股 NASDAQ 指數")
    world_hol_html = world_holidays_html(tw_now)

    scenario_badge_class = "bg-slate-100 text-slate-700 border-slate-200"
    if latest_data["scenario"] == "劇本一":
        scenario_badge_class = "bg-red-50 text-red-700 border-red-200"
    elif latest_data["scenario"] == "劇本二":
        scenario_badge_class = "bg-yellow-50 text-yellow-700 border-yellow-200"
    elif latest_data["scenario"] == "劇本三":
        scenario_badge_class = "bg-green-50 text-green-700 border-green-200"
    elif latest_data["scenario"] == "劇本四":
        scenario_badge_class = "bg-blue-50 text-blue-700 border-blue-200"

    price_color_class = "text-slate-400"
    if str(latest_data["night_price_change"]).startswith("+"):
        price_color_class = "text-red-500"
    elif str(latest_data["night_price_change"]).startswith("-"):
        price_color_class = "text-green-500"

    # 標題下的來源夜盤：有夜盤才補「期交所歸屬於哪個交易日」（休市那列不補）；跟「（中間…休市）」併成一個括號
    src_line = night_session_label(latest_data)
    if str(latest_data.get("night_price_change", "NA")) != "NA":
        belong = f"期交所將此盤歸屬於 {latest_data['date']} 交易日"
        src_line = src_line[:-1] + f"，{belong}）" if src_line.endswith("）") else src_line + f"（{belong}）"

    f_ah_str, f_ah_color = format_signed_num(latest_data.get('foreign_net_ah'))
    t_ah_str, t_ah_color = format_signed_num(latest_data.get('trust_net_ah'))
    d_ah_str, d_ah_color = format_signed_num(latest_data.get('dealer_net_ah'))

    f_full_str, f_full_color = format_signed_num(latest_data.get('foreign_net_full'))

    latest_dji, latest_dji_c = format_pts_str(latest_data.get('us_dji'))
    latest_ixic, latest_ixic_c = format_pts_str(latest_data.get('us_ixic'))
    latest_sox, latest_sox_c = format_pts_str(latest_data.get('us_sox'))

    history_rows_html = ""
    for item in history_records[:20]:
        change_str = str(item['night_price_change'])
        c_color = "text-slate-600"
        if change_str.startswith("+"):
            c_color = "text-red-500 font-bold"
        elif change_str.startswith("-"):
            c_color = "text-green-500 font-bold"

        haf_str, haf_color = format_signed_num(item.get('foreign_net_ah'))
        hat_str, hat_color = format_signed_num(item.get('trust_net_ah'))
        had_str, had_color = format_signed_num(item.get('dealer_net_ah'))

        hff_str, hff_color = format_signed_num(item.get('foreign_net_full'))
        hft_str, hft_color = format_signed_num(item.get('trust_net_full'))
        hfd_str, hfd_color = format_signed_num(item.get('dealer_net_full'))

        hdji, hdji_c = format_pts_str(item.get('us_dji'))
        hixic, hixic_c = format_pts_str(item.get('us_ixic'))
        hsox, hsox_c = format_pts_str(item.get('us_sox'))

        s_badge = "bg-slate-100 text-slate-600"
        if item['scenario'] == '劇本一':
            s_badge = "bg-red-100 text-red-700 font-bold"
        elif item['scenario'] == '劇本二':
            s_badge = "bg-yellow-100 text-yellow-700 font-bold"
        elif item['scenario'] == '劇本三':
            s_badge = "bg-green-100 text-green-700 font-bold"
        elif item['scenario'] == '劇本四':
            s_badge = "bg-blue-100 text-blue-700 font-bold"

        act_change = str(item.get('actual_change', 'NA'))
        act_color = "text-red-500 font-semibold" if act_change.startswith(
            "+") else "text-green-500 font-semibold" if act_change.startswith("-") else "text-slate-400"
        # 開盤後的漲跌（收盤 − 開盤第一筆）：劇本驗證看的是這段，跳空大的日子跟當日漲跌差很多
        intraday = str(item.get('intraday_change') or 'NA')
        intraday_html = (f'<div class="text-[10px] text-slate-400 whitespace-nowrap" title="收盤 − 開盤第一筆，劇本驗證看的是這段">開盤後 {intraday}</div>'
                         if intraday != 'NA' else '')

        verify_text, verify_note = verify_status_display(item)
        verify_note_html = f'<div class="text-[11px] text-slate-400 mt-1 whitespace-nowrap">{verify_note}</div>' if verify_note else ''

        history_rows_html += f"""
        <tr class="hover:bg-slate-50 transition-colors">
            <td class="py-3 px-3">
                <div class="font-semibold text-slate-700 whitespace-nowrap">{_fmt_md(item['date'])} <span class="text-[11px] text-slate-400 font-normal">{item['date'][:4]}</span></div>
                <div class="text-[11px] text-slate-400 mt-0.5 whitespace-nowrap">{night_session_label(item)}</div>
            </td>
            <td class="py-3 px-3 font-semibold whitespace-nowrap {c_color}">{item['night_price_change']}</td>
            <td class="py-3 px-3">
                <div class="font-semibold text-slate-700 whitespace-nowrap">{item['night_volume_ratio']}</div>
                <div class="text-[11px] text-slate-400 mt-0.5 whitespace-nowrap">{item.get('vol_formula_str', '')}</div>
            </td>
            <td class="py-3 px-3">
                <div class="text-xs space-y-0.5 whitespace-nowrap">
                    <div><span class="text-slate-400">外資:</span> <span class="{haf_color}">{haf_str}</span></div>
                    <div><span class="text-slate-400">投信:</span> <span class="{hat_color}">{hat_str}</span></div>
                    <div><span class="text-slate-400">自營:</span> <span class="{had_color}">{had_str}</span></div>
                </div>
            </td>
            <td class="py-3 px-3">
                <div class="text-xs space-y-0.5 whitespace-nowrap">
                    <div><span class="text-slate-400">外資:</span> <span class="{hff_color}">{hff_str}</span></div>
                    <div><span class="text-slate-400">投信:</span> <span class="{hft_color}">{hft_str}</span></div>
                    <div><span class="text-slate-400">自營:</span> <span class="{hfd_color}">{hfd_str}</span></div>
                </div>
            </td>
            <td class="py-3 px-3">
                <div class="text-xs space-y-0.5 whitespace-nowrap">
                    <div><span class="text-slate-400">道瓊:</span> <span class="{hdji_c}">{hdji}</span></div>
                    <div><span class="text-slate-400">那指:</span> <span class="{hixic_c}">{hixic}</span></div>
                    <div><span class="text-slate-400">費半:</span> <span class="{hsox_c}">{hsox}</span></div>
                </div>
            </td>
            <td class="py-3 px-3"><span class="inline-block whitespace-nowrap px-2.5 py-1 rounded-md text-xs {s_badge}">{item['scenario']}</span></td>
            <td class="py-3 px-3 text-center whitespace-nowrap">{item.get('sparkline_svg', '')}<div class="text-[11px] {act_color} mt-0.5" title="收盤 − 昨收">{act_change}</div>{intraday_html}</td>
            <td class="py-3 px-3"><span class="inline-block whitespace-nowrap px-2.5 py-1 rounded-md text-xs {item.get('verify_badge_class', 'bg-slate-100')}">{verify_text}</span>{verify_note_html}</td>
        </tr>
        """

    html_content = f"""<!DOCTYPE html>
<html lang="zh-TW">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>台指期開盤走勢預測儀表板</title>
    <script src="https://cdn.tailwindcss.com"></script>
</head>
<body class="bg-slate-50 min-h-screen p-4 md:p-8 font-sans">
    <div class="max-w-[1400px] mx-auto space-y-6">

        <!-- Header & Nav Tabs -->
        <div class="bg-white rounded-xl shadow-sm p-6 border border-slate-200">
            <div class="flex flex-col md:flex-row md:items-center justify-between gap-4">
                <div>
                    <h1 class="text-2xl font-bold text-slate-800">📊 台指期夜盤三大數據走勢預測</h1>
                    <p class="text-slate-500 text-sm mt-1">預測 <span class="font-bold text-slate-800">{_fmt_md(latest_data['date'])} 日盤</span> 開盤走勢，依據 <span class="font-bold text-slate-800">{_fmt_md(latest_data['prev_date'])} 夜盤</span></p>
                    <p class="text-slate-400 text-xs mt-0.5">{src_line}</p>
                </div>
                <div class="text-xs text-slate-500 md:text-right space-y-1">
                    <div>頁面產生時間：<span class="font-semibold text-slate-700">{tw_time_str}</span> <span class="text-slate-400">(UTC+8)</span></div>
                    <div>頁面產生時間：<span class="font-semibold text-slate-700">{utc_time_str}</span> <span class="text-slate-400">(UTC)</span></div>
                </div>
            </div>

            <div class="flex flex-wrap gap-2 mt-6 border-b border-slate-100 pb-2">
                <a href="./index.html" class="px-4 py-2 text-sm font-bold text-indigo-600 bg-indigo-50 rounded-lg border border-indigo-100">📊 台指期夜盤預測</a>
                <a href="./broker.html" class="px-4 py-2 text-sm font-medium text-slate-600 hover:bg-slate-100 rounded-lg transition-colors">🏦 主力券商買超分析</a>
                <a href="./stock.html" class="px-4 py-2 text-sm font-medium text-slate-600 hover:bg-slate-100 rounded-lg transition-colors">🎯 個股策略分析</a>
                <a href="./themes.html" class="px-4 py-2 text-sm font-medium text-slate-600 hover:bg-slate-100 rounded-lg transition-colors">🧩 族群漲跌排行</a>
                <a href="./us-tech.html" class="px-4 py-2 text-sm font-medium text-slate-600 hover:bg-slate-100 rounded-lg transition-colors">🇺🇸 美股科技連動</a>
                <a href="./night-futures.html" class="px-4 py-2 text-sm font-medium text-slate-600 hover:bg-slate-100 rounded-lg transition-colors">🌙 期貨走勢</a>
                <a href="./limit-up.html" class="px-4 py-2 text-sm font-medium text-slate-600 hover:bg-slate-100 rounded-lg transition-colors">🔥 最新漲停個股</a>
            </div>
        </div>
{world_hol_html}
        <!-- 3個月台股與美股原生 SVG K 線走勢圖區塊 -->
        <div class="grid grid-cols-1 md:grid-cols-2 gap-4">
            <div class="bg-white p-5 rounded-xl shadow-sm border border-slate-200">
                <div class="flex items-center justify-between mb-3">
                    <h2 class="text-sm font-bold text-slate-800">🇹🇼 台股加權指數 (TAIEX) 近 3 個月 K 線圖</h2>
                    <span class="text-xs font-semibold text-slate-400">3 Months Candlestick</span>
                </div>
                {tw_kline_svg}
            </div>

            <div class="bg-white p-5 rounded-xl shadow-sm border border-slate-200">
                <div class="flex items-center justify-between mb-3">
                    <h2 class="text-sm font-bold text-slate-800">🇺🇸 美股 NASDAQ 指數 (IXIC) 近 3 個月 K 線圖</h2>
                    <span class="text-xs font-semibold text-slate-400">3 Months Candlestick</span>
                </div>
                {us_kline_svg}
            </div>
        </div>

        <!-- 四大核心指標卡片 Grid -->
        <div class="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
            <div class="bg-white p-5 rounded-xl shadow-sm border border-slate-200">
                <span class="text-xs font-semibold text-slate-400 uppercase tracking-wider">1. 夜盤漲跌點數</span>
                <div class="text-3xl font-extrabold mt-2 {price_color_class}">
                    {latest_data['night_price_change']}
                </div>
                <p class="text-xs text-slate-400 mt-2">門檻：超過 ±300 點代表預期大變</p>
            </div>

            <div class="bg-white p-5 rounded-xl shadow-sm border border-slate-200">
                <span class="text-xs font-semibold text-slate-400 uppercase tracking-wider">2. 夜盤量佔比</span>
                <div class="text-3xl font-extrabold text-slate-800 mt-2">
                    {latest_data['night_volume_ratio']}
                </div>
                <p class="text-xs text-slate-500 mt-2">訊號強度：<span class="font-bold text-indigo-600">{latest_data['trust_signal']}</span></p>
                <div class="mt-2 pt-2 border-t border-slate-100 text-[11px] text-slate-400">
                    計算算式：{latest_data.get('vol_formula_str', 'NA')}
                </div>
            </div>

            <div class="bg-white p-5 rounded-xl shadow-sm border border-slate-200">
                <span class="text-xs font-semibold text-slate-400 uppercase tracking-wider">3. 三大法人多空淨額 (夜盤)</span>
                <div class="text-3xl font-extrabold text-slate-800 mt-2">
                    <span class="{f_ah_color}">{f_ah_str}</span> <span class="text-sm font-normal text-slate-500">口 (外資夜盤)</span>
                </div>
                <p class="text-xs text-slate-400 mt-1">劇本對照門檻：超過 ±1,000 口</p>
                <div class="mt-2 pt-2 border-t border-slate-100 flex justify-between text-xs text-slate-500">
                    <div>投信(夜): <span class="{t_ah_color} font-medium">{t_ah_str}</span></div>
                    <div>外資(全): <span class="{f_full_color} font-medium">{f_full_str}</span></div>
                </div>
            </div>

            <div class="bg-white p-5 rounded-xl shadow-sm border border-slate-200">
                <span class="text-xs font-semibold text-slate-400 uppercase tracking-wider">4. 美股三大指數 (點數)</span>
                <div class="mt-2 space-y-1">
                    <div class="flex justify-between items-center text-sm">
                        <span class="text-slate-500 font-medium">道瓊 (DJI):</span>
                        <span class="{latest_dji_c}">{latest_dji}</span>
                    </div>
                    <div class="flex justify-between items-center text-sm">
                        <span class="text-slate-500 font-medium">NASDAQ:</span>
                        <span class="{latest_ixic_c}">{latest_ixic}</span>
                    </div>
                    <div class="flex justify-between items-center text-sm">
                        <span class="text-slate-500 font-medium">費半 (SOX):</span>
                        <span class="{latest_sox_c}">{latest_sox}</span>
                    </div>
                </div>
                <p class="text-[11px] text-slate-400 mt-2">{_fmt_md(latest_data['prev_date'])} 美股收盤漲跌點數（與來源夜盤同一時段）</p>
            </div>
        </div>

        <!-- 今日開盤預測劇本 -->
        <div class="bg-white rounded-xl shadow-sm p-6 border border-slate-200">
            <h2 class="text-lg font-bold text-slate-800 mb-4">🔮 今日開盤預測劇本</h2>

            <div class="p-5 rounded-xl border-2 {scenario_badge_class} mb-6">
                <div class="flex items-center space-x-2">
                    <span class="font-bold text-xl">{latest_data['scenario']}</span>
                </div>
                <p class="mt-2 text-base font-semibold">{latest_data['forecast_desc']}</p>
            </div>

            <!-- 四種劇本對照指南 -->
            <div class="mt-6">
                <h3 class="text-sm font-semibold text-slate-600 mb-3">📋 四種實戰劇本對照指南</h3>
                <div class="overflow-x-auto">
                    <table class="w-full text-sm text-left text-slate-600 border-collapse">
                        <thead class="text-xs text-slate-700 uppercase bg-slate-100">
                            <tr>
                                <th class="py-3 px-4 rounded-l-lg">劇本</th>
                                <th class="py-3 px-4">夜盤漲跌</th>
                                <th class="py-3 px-4">外資多空淨額 (夜盤)</th>
                                <th class="py-3 px-4 rounded-r-lg">預期走勢</th>
                            </tr>
                        </thead>
                        <tbody class="divide-y divide-slate-100">
                            <tr class="hover:bg-slate-50 {'bg-red-50/60 font-medium' if latest_data['scenario'] == '劇本一' else ''}">
                                <td class="py-3 px-4 font-bold text-red-600">劇本一</td>
                                <td class="py-3 px-4 text-red-500">上漲</td>
                                <td class="py-3 px-4 text-red-500">正數（看多）</td>
                                <td class="py-3 px-4">漲勢紮實，開盤後容易持續往上走。</td>
                            </tr>
                            <tr class="hover:bg-slate-50 {'bg-yellow-50/60 font-medium' if latest_data['scenario'] == '劇本二' else ''}">
                                <td class="py-3 px-4 font-bold text-yellow-600">劇本二</td>
                                <td class="py-3 px-4 text-red-500">上漲</td>
                                <td class="py-3 px-4 text-green-500">負數（看空）</td>
                                <td class="py-3 px-4">力道不足，容易出現開高走低，隨後殺下來。</td>
                            </tr>
                            <tr class="hover:bg-slate-50 {'bg-green-50/60 font-medium' if latest_data['scenario'] == '劇本三' else ''}">
                                <td class="py-3 px-4 font-bold text-green-600">劇本三</td>
                                <td class="py-3 px-4 text-green-500">下跌</td>
                                <td class="py-3 px-4 text-green-500">負數（看空）</td>
                                <td class="py-3 px-4">跌勢延續，不建議貿然抄底，因為可能會持續下跌。</td>
                            </tr>
                            <tr class="hover:bg-slate-50 {'bg-blue-50/60 font-medium' if latest_data['scenario'] == '劇本四' else ''}">
                                <td class="py-3 px-4 font-bold text-blue-600">劇本四</td>
                                <td class="py-3 px-4 text-red-500">下跌</td>
                                <td class="py-3 px-4 text-red-500">正數（看多）</td>
                                <td class="py-3 px-4">開低反彈，外資未跟著殺盤，反彈機率高。</td>
                            </tr>
                        </tbody>
                    </table>
                </div>
            </div>
        </div>

        <!-- 過去 20 個交易日歷史紀錄與當日走勢比對表格 -->
        <div class="bg-white rounded-xl shadow-sm p-6 border border-slate-200">
            <div class="flex items-center justify-between mb-4">
                <h2 class="text-lg font-bold text-slate-800">🗓️ 過去 20 個交易日歷史紀錄與實測比對</h2>
                <a href="./data/history.json" target="_blank" class="text-xs text-indigo-600 hover:underline">📥 下載完整 history.json</a>
            </div>
            <div class="overflow-x-auto">
                <table class="w-full text-sm text-left text-slate-600 border-collapse">
                    <thead class="text-xs text-slate-700 uppercase bg-slate-100">
                        <tr>
                            <th class="py-3 px-3 rounded-l-lg whitespace-nowrap">預測日盤 / 來源夜盤</th>
                            <th class="py-3 px-3 whitespace-nowrap">夜盤漲跌</th>
                            <th class="py-3 px-3 whitespace-nowrap">夜盤量佔比 (算式)</th>
                            <th class="py-3 px-3 whitespace-nowrap">三大法人淨額 (夜盤)</th>
                            <th class="py-3 px-3 whitespace-nowrap">三大法人淨額 (全日)</th>
                            <th class="py-3 px-3 whitespace-nowrap">美股指數 (對應夜盤)</th>
                            <th class="py-3 px-3 whitespace-nowrap">預測劇本</th>
                            <th class="py-3 px-3 text-center whitespace-nowrap">當日加權指數走勢<br><span class="font-normal normal-case">(09:00~13:30)</span></th>
                            <th class="py-3 px-3 rounded-r-lg whitespace-nowrap">型態驗證</th>
                        </tr>
                    </thead>
                    <tbody class="divide-y divide-slate-100">
                        {history_rows_html}
                    </tbody>
                </table>
            </div>
        </div>

        <!-- Footer -->
        <footer class="text-center text-xs text-slate-400 py-4">
            資料來源：台灣期貨交易所 (TAIFEX) & 台灣證券交易所 (TWSE) & Yahoo Finance | 自動化發布 via GitHub Actions & Pages
        </footer>
    </div>
</body>
</html>
"""
    with open("index.html", "w", encoding="utf-8") as f:
        f.write(html_content)
    print("成功產生 index.html！")


def render_top_cards(items_list, category_label, theme="indigo"):
    if not items_list:
        return f'<div class="col-span-full p-8 text-center bg-white rounded-xl text-slate-400 text-sm">今日無{category_label}買超紀錄或目前為休市期間 (NA)</div>'

    badge_bg = f"bg-{theme}-50"
    badge_text = f"text-{theme}-700"
    badge_border = f"border-{theme}-100"
    count_bg = f"bg-{theme}-50"
    count_text = f"text-{theme}-700"

    cards_html = ""
    for rank, item in enumerate(items_list, start=1):
        brokers_badge = "".join([
            f'<span class="px-2 py-0.5 text-[11px] {badge_bg} {badge_text} rounded border {badge_border} font-medium">{b}</span>'
            for b in item["brokers"]
        ])
        price_str = f" (${item['price']})" if item.get("price") is not None else ""

        cards_html += f"""
        <div class="bg-white p-5 rounded-xl shadow-sm border border-slate-200 flex flex-col justify-between">
            <div>
                <div class="flex items-center justify-between mb-2">
                    <span class="px-2.5 py-0.5 text-xs font-bold bg-slate-800 text-white rounded-full">第 {rank} 名</span>
                    <span class="text-xs font-bold {count_text} {count_bg} px-2 py-1 rounded-md">{item['count']} 家券商</span>
                </div>
                <h3 class="text-lg font-extrabold text-slate-800 my-1">{stock_link(item, item['stock'])} <span class="text-sm font-semibold text-slate-500">{price_str}</span></h3>
                <div class="flex flex-wrap gap-1 my-3">
                    {brokers_badge}
                </div>
            </div>
            <div class="pt-3 border-t border-slate-100 flex justify-between items-center text-xs">
                <span class="text-slate-400">總買超淨張數:</span>
                <span class="text-base font-extrabold text-red-500">+{item['total_net_buy']:,} 張</span>
            </div>
        </div>
        """
    return cards_html


def generate_broker_html(broker_records):
    latest_data = broker_records[0] if broker_records else {
        "date": "NA", "top_stocks": [], "top_etfs": [],
        "top_domestic_stocks": [], "top_domestic_volume_stocks": [],
        "top_foreign_stocks": []
    }

    utc_now = datetime.now(timezone.utc)
    tw_now = utc_now + timedelta(hours=8)
    utc_time_str = utc_now.strftime('%Y/%m/%d %H:%M:%S')
    tw_time_str = tw_now.strftime('%Y/%m/%d %H:%M:%S')

    top_stocks_html = render_top_cards(latest_data.get("top_stocks", []), "個股", "indigo")
    top_etfs_html = render_top_cards(latest_data.get("top_etfs", []), "ETF", "indigo")
    top_dom_stocks_html = render_top_cards(latest_data.get("top_domestic_stocks", []), "隔日沖內資個股 (家數)", "purple")
    top_dom_vol_stocks_html = render_top_cards(latest_data.get("top_domestic_volume_stocks", []), "內資總買超張數個股", "emerald")
    top_for_stocks_html = render_top_cards(latest_data.get("top_foreign_stocks", []), "隔日沖外資個股", "blue")

    history_broker_rows = ""
    for record in broker_records[:20]:
        stock_str_list = []
        for s in record.get("top_stocks", [])[:5]:
            p_str = f" (${s['price']})" if s.get("price") is not None else ""
            stock_str_list.append(
                f'<span class="inline-block bg-slate-50 border border-slate-200 px-2 py-1 rounded text-xs mr-1 mb-1"><b>{stock_link(s, s["stock"])}</b><span class="text-slate-500 font-normal">{p_str}</span> ({s["count"]}家: +{s["total_net_buy"]:,}張)</span>'
            )
        stocks_display = "".join(stock_str_list) if stock_str_list else '<span class="text-slate-400 text-xs">無紀錄</span>'

        etf_str_list = []
        for e in record.get("top_etfs", [])[:5]:
            ep_str = f" (${e['price']})" if e.get("price") is not None else ""
            etf_str_list.append(
                f'<span class="inline-block bg-indigo-50/50 border border-indigo-100 px-2 py-1 rounded text-xs mr-1 mb-1 text-indigo-900"><b>{stock_link(e, e["stock"])}</b><span class="text-slate-500 font-normal">{ep_str}</span> ({e["count"]}家: +{e["total_net_buy"]:,}張)</span>'
            )
        etfs_display = "".join(etf_str_list) if etf_str_list else '<span class="text-slate-400 text-xs">無紀錄</span>'

        dom_str_list = []
        for d in record.get("top_domestic_stocks", [])[:3]:
            dom_str_list.append(
                f'<span class="inline-block bg-purple-50/50 border border-purple-100 px-2 py-1 rounded text-xs mr-1 mb-1 text-purple-900"><b>{stock_link(d, d["stock"])}</b> ({d["count"]}家: +{d["total_net_buy"]:,}張)</span>'
            )
        dom_display = "".join(dom_str_list) if dom_str_list else '<span class="text-slate-400 text-xs">無紀錄</span>'

        for_str_list = []
        for f_stk in record.get("top_foreign_stocks", [])[:3]:
            for_str_list.append(
                f'<span class="inline-block bg-blue-50/50 border border-blue-100 px-2 py-1 rounded text-xs mr-1 mb-1 text-blue-900"><b>{stock_link(f_stk, f_stk["stock"])}</b> ({f_stk["count"]}家: +{f_stk["total_net_buy"]:,}張)</span>'
            )
        for_display = "".join(for_str_list) if for_str_list else '<span class="text-slate-400 text-xs">無紀錄</span>'

        history_broker_rows += f"""
        <tr class="hover:bg-slate-50 transition-colors">
            <td class="py-3 px-4 font-semibold text-slate-700 whitespace-nowrap">{record['date']}</td>
            <td class="py-3 px-4">{stocks_display}</td>
            <td class="py-3 px-4">{etfs_display}</td>
            <td class="py-3 px-4">{dom_display}</td>
            <td class="py-3 px-4">{for_display}</td>
        </tr>
        """

    html_content = f"""<!DOCTYPE html>
<html lang="zh-TW">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>主力券商買超個股與 ETF 分析</title>
    <script src="https://cdn.tailwindcss.com"></script>
</head>
<body class="bg-slate-50 min-h-screen p-4 md:p-8 font-sans">
    <div class="max-w-[1400px] mx-auto space-y-6">

        <!-- Header & Nav Tabs -->
        <div class="bg-white rounded-xl shadow-sm p-6 border border-slate-200">
            <div class="flex flex-col md:flex-row md:items-center justify-between gap-4">
                <div>
                    <h1 class="text-2xl font-bold text-slate-800">🏦 12 大關鍵主力券商分點聯合買超分析</h1>
                    <p class="text-slate-500 text-sm mt-1">
                        <b>內資(7家)</b>：凱基台北、元大土城永寧、富邦建國、凱基市政、凱基虎尾、富邦虎尾、凱基松山 ｜ 
                        <b>外資(5家)</b>：摩根大通、美商高盛、新加坡商瑞銀、美林、港商野村
                    </p>
                </div>
                <div class="text-xs text-slate-500 md:text-right space-y-1">
                    <div>頁面產生時間：<span class="font-semibold text-slate-700">{tw_time_str}</span> <span class="text-slate-400">(UTC+8)</span></div>
                    <div>頁面產生時間：<span class="font-semibold text-slate-700">{utc_time_str}</span> <span class="text-slate-400">(UTC)</span></div>
                </div>
            </div>

            <div class="flex flex-wrap gap-2 mt-6 border-b border-slate-100 pb-2">
                <a href="./index.html" class="px-4 py-2 text-sm font-medium text-slate-600 hover:bg-slate-100 rounded-lg transition-colors">📊 台指期夜盤預測</a>
                <a href="./broker.html" class="px-4 py-2 text-sm font-bold text-indigo-600 bg-indigo-50 rounded-lg border border-indigo-100">🏦 主力券商買超分析</a>
                <a href="./stock.html" class="px-4 py-2 text-sm font-medium text-slate-600 hover:bg-slate-100 rounded-lg transition-colors">🎯 個股策略分析</a>
                <a href="./themes.html" class="px-4 py-2 text-sm font-medium text-slate-600 hover:bg-slate-100 rounded-lg transition-colors">🧩 族群漲跌排行</a>
                <a href="./us-tech.html" class="px-4 py-2 text-sm font-medium text-slate-600 hover:bg-slate-100 rounded-lg transition-colors">🇺🇸 美股科技連動</a>
                <a href="./night-futures.html" class="px-4 py-2 text-sm font-medium text-slate-600 hover:bg-slate-100 rounded-lg transition-colors">🌙 期貨走勢</a>
                <a href="./limit-up.html" class="px-4 py-2 text-sm font-medium text-slate-600 hover:bg-slate-100 rounded-lg transition-colors">🔥 最新漲停個股</a>
            </div>
        </div>

        <!-- 區塊一：今日 Top 10 全主力券商買超個股 (不含 ETF) -->
        <div class="bg-white rounded-xl shadow-sm p-6 border border-slate-200">
            <div class="flex items-center justify-between mb-4">
                <div>
                    <h2 class="text-lg font-bold text-slate-800">🔥 今日 12 大主力券商聯合買超 Top 10 個股</h2>
                    <p class="text-xs text-slate-400 mt-0.5">資料日期：{latest_data['date']} | 排除 ETF | 優先比對「買超券商數」，數量相同時比對「總買超張數」</p>
                </div>
            </div>
            <div class="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-5 gap-4">
                {top_stocks_html}
            </div>
        </div>

        <!-- 區塊二：今日 Top 10 全主力券商買超 ETF -->
        <div class="bg-white rounded-xl shadow-sm p-6 border border-slate-200">
            <div class="flex items-center justify-between mb-4">
                <div>
                    <h2 class="text-lg font-bold text-indigo-900">📊 今日 12 大主力券商聯合買超 Top 10 ETF</h2>
                    <p class="text-xs text-slate-400 mt-0.5">資料日期：{latest_data['date']} | 專屬 ETF 排名 | 優先比對「買超券商數」，數量相同時比對「總買超張數」</p>
                </div>
            </div>
            <div class="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-5 gap-4">
                {top_etfs_html}
            </div>
        </div>

        <!-- 區塊三：隔日沖內資分點聯合買超 Top 10 個股 (依聯合家數排名) -->
        <div class="bg-white rounded-xl shadow-sm p-6 border border-purple-200">
            <div class="flex items-center justify-between mb-4">
                <div>
                    <h2 class="text-lg font-bold text-purple-900">⚡ 隔日沖內資分點聯合買超 Top 10 個股 (共買家數)</h2>
                    <p class="text-xs text-slate-400 mt-0.5">資料日期：{latest_data['date']} | 監控分點：<b>凱基台北、元大土城永寧、富邦建國、凱基市政、凱基虎尾、富邦虎尾、凱基松山</b> | 優先比對「買超券商數」</p>
                </div>
            </div>
            <div class="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-5 gap-4">
                {top_dom_stocks_html}
            </div>
        </div>

        <!-- 區塊四：內資分點總買超張數 Top 10 個股 (依合計總張數排名) -->
        <div class="bg-white rounded-xl shadow-sm p-6 border border-emerald-200">
            <div class="flex items-center justify-between mb-4">
                <div>
                    <h2 class="text-lg font-bold text-emerald-900">📈 內資隔日沖分點總買超張數 Top 10</h2>
                    <p class="text-xs text-slate-400 mt-0.5">資料日期：{latest_data['date']} | 依 7 大內資分點「合計總買超張數」高低直接排名 | 排除 ETF</p>
                </div>
            </div>
            <div class="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-5 gap-4">
                {top_dom_vol_stocks_html}
            </div>
        </div>

        <!-- 區塊五：隔日沖外資分點聯合買超 Top 10 個股 -->
        <div class="bg-white rounded-xl shadow-sm p-6 border border-blue-200">
            <div class="flex items-center justify-between mb-4">
                <div>
                    <h2 class="text-lg font-bold text-blue-900">🌍 隔日沖外資分點聯合買超 Top 10 個股分析</h2>
                    <p class="text-xs text-slate-400 mt-0.5">資料日期：{latest_data['date']} | 監控分點：<b>摩根大通、美商高盛、新加坡商瑞銀、美林、港商野村</b> | 排除 ETF</p>
                </div>
            </div>
            <div class="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-5 gap-4">
                {top_for_stocks_html}
            </div>
        </div>

        <!-- 區塊六：歷史紀錄表格 -->
        <div class="bg-white rounded-xl shadow-sm p-6 border border-slate-200">
            <div class="flex items-center justify-between mb-4">
                <h2 class="text-lg font-bold text-slate-800">🗓️ 過去 20 個交易日主力買超歷史紀錄 (全分流)</h2>
                <a href="./data/broker_history.json" target="_blank" class="text-xs text-indigo-600 hover:underline">📥 下載完整 broker_history.json</a>
            </div>
            <div class="overflow-x-auto">
                <table class="w-full text-sm text-left text-slate-600 border-collapse">
                    <thead class="text-xs text-slate-700 uppercase bg-slate-100">
                        <tr>
                            <th class="py-3 px-4 rounded-l-lg whitespace-nowrap">交易日期</th>
                            <th class="py-3 px-4">主力券商個股 Top 5</th>
                            <th class="py-3 px-4">主力券商 ETF Top 5</th>
                            <th class="py-3 px-4">內資隔日沖 Top 3</th>
                            <th class="py-3 px-4 rounded-r-lg">外資主力 Top 3</th>
                        </tr>
                    </thead>
                    <tbody class="divide-y divide-slate-100">
                        {history_broker_rows}
                    </tbody>
                </table>
            </div>
        </div>

        <!-- Footer -->
        <footer class="text-center text-xs text-slate-400 py-4">
            資料來源：富邦證券 MoneyDJ 分點明細查詢 & 證交所 API | 自動化發布 via GitHub Actions & Pages
        </footer>
    </div>
</body>
</html>
"""
    with open("broker.html", "w", encoding="utf-8") as f:
        f.write(html_content)
    print("成功產生新增全分點的 broker.html！")