def generate_svg_sparkline(prices):
    if not prices or len(prices) < 2:
        return '<span class="text-xs text-slate-400">無圖表</span>'
    open_price, close_price = prices[0], prices[-1]
    is_up = close_price >= open_price
    color = "#ef4444" if is_up else "#22c55e"

    min_p, max_p = min(prices), max(prices)
    price_range = (max_p - min_p) if max_p != min_p else 1
    width, height = 110, 28
    points = []
    for idx, p in enumerate(prices):
        x = (idx / (len(prices) - 1)) * width
        y = height - ((p - min_p) / price_range) * (height - 4) - 2
        points.append(f"{x:.1f},{y:.1f}")

    polyline_str = " ".join(points)
    return f'<svg width="{width}" height="{height}" class="inline-block overflow-visible" title="開: {open_price:.0f} | 收: {close_price:.0f}"><polyline fill="none" stroke="{color}" stroke-width="1.8" points="{polyline_str}" /></svg>'


def _fmt_vol(v):
    return f"{v:,.0f}" if v >= 10 else f"{v:,.1f}"


def generate_svg_kline_chart(ohlc_data, title, width=580, height=280,
                             vol_label="成交量", vol_unit="億", vol_div=1e8):
    """
    日 K + 月線；資料有 vol 時在下方加一格成交量長條（顏色跟該日 K 棒一樣：紅漲綠跌）。
    vol 以 vol_div 換算成 vol_unit 顯示（目前只有台股：證交所成交金額，元→億）。
    """
    if not ohlc_data or len(ohlc_data) < 2:
        return f'''
        <div class="flex items-center justify-center h-[280px] bg-slate-50 text-slate-400 text-xs rounded-lg border border-slate-100">
            ⚠️ 數據載入中或休市無資料
        </div>
        '''

    ma_color = "#f59e0b"
    ma_values = [d.get('ma20') for d in ohlc_data]
    highs = [d['high'] for d in ohlc_data] + [v for v in ma_values if v is not None]
    lows = [d['low'] for d in ohlc_data] + [v for v in ma_values if v is not None]
    min_price = min(lows)
    max_price = max(highs)
    price_range = max_price - min_price if max_price != min_price else 1.0

    vols = [d.get('vol') for d in ohlc_data]
    has_vol = any(v for v in vols)
    vol_gap, vol_h = 26, 64
    if has_vol:
        height += vol_gap + vol_h

    padding_top, padding_bottom, padding_left, padding_right = 20, 30, 60, 15
    chart_w = width - padding_left - padding_right
    chart_h = height - padding_top - padding_bottom - (vol_gap + vol_h if has_vol else 0)
    vol_top = padding_top + chart_h + vol_gap
    vol_bottom = vol_top + vol_h
    vol_max = max((v for v in vols if v), default=1) / vol_div

    num_bars = len(ohlc_data)
    bar_spacing = chart_w / num_bars
    bar_width = max(2.5, bar_spacing * 0.65)

    def price_to_y(p):
        return padding_top + chart_h - ((p - min_price) / price_range) * chart_h

    svg_elements = []
    num_grid_lines = 4
    for i in range(num_grid_lines + 1):
        price_val = min_price + (price_range * i / num_grid_lines)
        y_pos = price_to_y(price_val)
        svg_elements.append(
            f'<line x1="{padding_left}" y1="{y_pos:.1f}" x2="{width - padding_right}" y2="{y_pos:.1f}" stroke="#f1f5f9" stroke-width="1" />')
        svg_elements.append(
            f'<text x="{padding_left - 8}" y="{y_pos + 3.5:.1f}" font-size="10" fill="#94a3b8" text-anchor="end">{price_val:,.0f}</text>')

    if num_bars >= 3:
        sample_indices = [0, num_bars // 2, num_bars - 1]
        for idx in sample_indices:
            x_pos = padding_left + (idx + 0.5) * bar_spacing
            date_label = ohlc_data[idx]['time']
            svg_elements.append(
                f'<text x="{x_pos:.1f}" y="{height - 8}" font-size="10" fill="#94a3b8" text-anchor="middle">{date_label}</text>')

    if has_vol:
        # 量能格：底線＋最大量刻度，左上標名稱與最後一天的量
        svg_elements.append(
            f'<line x1="{padding_left}" y1="{vol_bottom}" x2="{width - padding_right}" y2="{vol_bottom}" stroke="#e2e8f0" stroke-width="1" />')
        svg_elements.append(
            f'<line x1="{padding_left}" y1="{vol_top}" x2="{width - padding_right}" y2="{vol_top}" stroke="#f1f5f9" stroke-width="1" />')
        svg_elements.append(
            f'<text x="{padding_left - 8}" y="{vol_top + 3.5}" font-size="10" fill="#94a3b8" text-anchor="end">{_fmt_vol(vol_max)}</text>')
        svg_elements.append(
            f'<text x="{padding_left - 8}" y="{vol_bottom + 3.5}" font-size="10" fill="#94a3b8" text-anchor="end">0</text>')
        last_vol = next((d for d in reversed(ohlc_data) if d.get('vol')), None)
        vol_title = f"{vol_label}（{vol_unit}）"
        if last_vol:
            vol_title += f" {last_vol['time'][5:].replace('-', '/')} {_fmt_vol(last_vol['vol'] / vol_div)}"
        svg_elements.append(
            f'<text x="{padding_left + 2}" y="{vol_top - 7}" font-size="10" fill="#64748b">{vol_title}</text>')

    tooltips = []
    for idx, d in enumerate(ohlc_data):
        x_center = padding_left + (idx + 0.5) * bar_spacing
        x_left = x_center - (bar_width / 2)

        o_y = price_to_y(d['open'])
        c_y = price_to_y(d['close'])
        h_y = price_to_y(d['high'])
        l_y = price_to_y(d['low'])

        is_up = d['close'] >= d['open']
        color = "#ef4444" if is_up else "#22c55e"

        top_y = min(o_y, c_y)
        body_h = max(abs(c_y - o_y), 1.5)

        tooltip = f"{d['time']} &#10;開: {d['open']:,.1f} &#10;高: {d['high']:,.1f} &#10;低: {d['low']:,.1f} &#10;收: {d['close']:,.1f}"
        if d.get('ma20') is not None:
            tooltip += f" &#10;月線: {d['ma20']:,.1f}"
        if has_vol:
            tooltip += f" &#10;{vol_label}: {_fmt_vol(d['vol'] / vol_div) + ' ' + vol_unit if d.get('vol') else '無資料'}"
        tooltips.append(tooltip)

        svg_elements.append(
            f'<line x1="{x_center:.1f}" y1="{h_y:.1f}" x2="{x_center:.1f}" y2="{l_y:.1f}" stroke="{color}" stroke-width="1.2" />')
        svg_elements.append(
            f'<rect x="{x_left:.1f}" y="{top_y:.1f}" width="{bar_width:.1f}" height="{body_h:.1f}" fill="{color}" rx="0.5" />')

        if has_vol and d.get('vol'):
            v_h = max(d['vol'] / vol_div / vol_max * vol_h, 1)
            svg_elements.append(
                f'<rect x="{x_left:.1f}" y="{vol_bottom - v_h:.1f}" width="{bar_width:.1f}" height="{v_h:.1f}" fill="{color}" fill-opacity="0.6" rx="0.5" />')

    # 月線 (20 日均線)：斷點處分段，避免缺值時連成錯誤的直線
    segments, current = [], []
    for idx, v in enumerate(ma_values):
        if v is None:
            if len(current) > 1:
                segments.append(current)
            current = []
            continue
        current.append(f"{padding_left + (idx + 0.5) * bar_spacing:.1f},{price_to_y(v):.1f}")
    if len(current) > 1:
        segments.append(current)
    for seg in segments:
        svg_elements.append(
            f'<polyline fill="none" stroke="{ma_color}" stroke-width="2" stroke-linejoin="round" points="{" ".join(seg)}" pointer-events="none" />')

    last_ma = next((v for v in reversed(ma_values) if v is not None), None)
    if last_ma is not None:
        svg_elements.append(
            f'<line x1="{padding_left + 2}" y1="9" x2="{padding_left + 18}" y2="9" stroke="{ma_color}" stroke-width="2" />'
            f'<text x="{padding_left + 23}" y="12.5" font-size="10" fill="#64748b">月線 (MA20) {last_ma:,.1f}</text>')

    # 每天一整欄透明感應區（K 棒＋量），滑過任一處都能看到當天數字
    hit_bottom = vol_bottom if has_vol else padding_top + chart_h
    for idx, tip in enumerate(tooltips):
        svg_elements.append(
            f'<rect x="{padding_left + idx * bar_spacing:.1f}" y="{padding_top}" width="{bar_spacing:.1f}" height="{hit_bottom - padding_top:.1f}" fill="transparent"><title>{tip}</title></rect>')

    elements_str = "\n".join(svg_elements)
    return f'<svg viewBox="0 0 {width} {height}" class="w-full h-auto overflow-visible font-sans">{elements_str}</svg>'