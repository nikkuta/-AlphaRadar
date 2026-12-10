// AlphaRadar V3.18 - ECharts 趋势图与 K 线弹窗模块

// ── 1B. 核心指标趋势图 ──────────────────────────────────
let chartCount250yInstance = null;
let chartWidth50Instance = null;
let chartAmountInstance = null;

function renderBreadthCharts(breadth, selectedDate) {
    if (!breadth || breadth.length < 2) {
        document.getElementById('chartCount250y').innerHTML =
            '<div class="flex items-center justify-center h-full text-slate-600 text-xs">历史数据不足，趋势图将在数据积累后显示</div>';
        document.getElementById('chartWidth50').innerHTML =
            '<div class="flex items-center justify-center h-full text-slate-600 text-xs">历史数据不足，趋势图将在数据积累后显示</div>';
        return;
    }

    const dates = breadth.map(d => d.date);
    const count250y = breadth.map(d => d.count_250y);
    const width50 = breadth.map(d => d.width_50);

    // 计算 MA10（窗口内含 null/非有限值时返回 null，避免按 0 累加拉低均线）
    const calcMA10 = (arr) => {
        const result = [];
        for (let i = 0; i < arr.length; i++) {
            if (i < 9) { result.push(null); continue; }
            let sum = 0, valid = true;
            for (let j = i - 9; j <= i; j++) {
                if (arr[j] == null || !Number.isFinite(Number(arr[j]))) { valid = false; break; }
                sum += Number(arr[j]);
            }
            result.push(valid ? +(sum / 10).toFixed(1) : null);
        }
        return result;
    };
    const ma10 = calcMA10(count250y);
    const widthMa10 = calcMA10(width50);

    // 找到选中日期在 breadth 数组中的位置；标题日期始终使用实际渲染数据点的日期
    const selIdx = dates.indexOf(selectedDate);
    const dispIdx = selIdx >= 0 ? selIdx : dates.length - 1;
    const actualDate = dates[dispIdx] || selectedDate || '';
    const todayCount = count250y[dispIdx];
    const todayWidth = width50[dispIdx];
    const dispMA10 = ma10[dispIdx];
    const dispWidthMA10 = widthMa10[dispIdx];
    const dateLabel = actualDate ? (actualDate.slice(4, 6) + '/' + actualDate.slice(6, 8)) : '今日';
    document.getElementById('count250yToday').textContent = dateLabel + ': ' + fmtNum(todayCount, 0) + ' 家' + (dispMA10 != null ? '  MA10: ' + fmtNum(dispMA10, 1) : '');
    document.getElementById('width50Today').textContent = dateLabel + ': ' + fmtNum(todayWidth, 1) + '%' + (dispWidthMA10 != null ? '  MA10: ' + fmtNum(dispWidthMA10, 1) + '%' : '');

    // Chart option factory
    const dataLen = dates.length;
    const zoomStart = Math.max(0, Math.floor((1 - 20 / dataLen) * 100));
    const chartOpts = (values, name, color, markLineVal, yFormatter) => {
        // 计算稀疏 Y 轴刻度（约 4~5 格）
        const dataMax = Math.max(...values.filter(v => v != null), 1);
        const raw = dataMax / 4;
        const mag = Math.pow(10, Math.floor(Math.log10(raw)));
        const yInterval = Math.ceil(raw / mag) * mag;
        const yMax = yInterval * 4;
        return {
        grid: { top: 15, right: 6, bottom: 25, left: 38 },
        xAxis: {
            type: 'category', data: dates,
            axisLine: { lineStyle: { color: '#475569' } },
            axisLabel: { color: '#94a3b8', fontSize: 10, rotate: 30,
                formatter: formatAxisDate },
        },
        yAxis: {
            type: 'value', max: yMax, interval: yInterval,
            axisLine: { lineStyle: { color: '#475569' } },
            axisLabel: { color: '#94a3b8', fontSize: 10, formatter: yFormatter },
            splitLine: { lineStyle: { color: '#1e293b' } },
        },
        dataZoom: [{ type: 'inside', start: zoomStart, end: 100 }],
        series: [{
            name, type: 'line', data: values,
            lineStyle: { color, width: 2 },
            itemStyle: { color },
            symbol: 'none',
            areaStyle: { color: new echarts.graphic.LinearGradient(0,0,0,1,
                [{offset:0, color: color+'40'},{offset:1, color: color+'05'}]) },
            markPoint: {
                data: [{ name: '当日', coord: [dates.length-1, values[values.length-1]],
                    value: yFormatter ? yFormatter(values[values.length-1]) : values[values.length-1],
                    symbol: 'pin', symbolSize: 32,
                    label: { color: '#fff', fontSize: 10, fontWeight: 'bold' },
                    itemStyle: { color: color } }],
            },
        }],
        tooltip: { show: false },
    };
};

    // 十字光标 tooltip 公共配置
    const crosshairTooltip = {
        trigger: 'axis',
        axisPointer: {
            type: 'cross',
            crossStyle: { color: '#475569' },
            lineStyle: { color: '#475569', type: 'dashed' },
            label: { backgroundColor: '#334155', color: '#e2e8f0', fontSize: 10 },
        },
        backgroundColor: 'rgba(15,23,42,0.92)',
        borderColor: '#334155',
        borderWidth: 1,
        textStyle: { color: '#e2e8f0', fontSize: 11 },
        padding: [6, 10],
    };

    // count_250y chart
    const countDom = document.getElementById('chartCount250y');
    if (chartCount250yInstance) chartCount250yInstance.dispose();
    chartCount250yInstance = echarts.init(countDom);
    chartCount250yInstance.setOption({
        ...chartOpts(count250y, 'count_250y', '#38bdf8', null, v => v),
        tooltip: {
            ...crosshairTooltip,
            formatter: function(params) {
                const date = params[0]?.axisValue || '';
                let html = '<div style="font-size:10px;color:#94a3b8;margin-bottom:4px">' + date + '</div>';
                params.forEach(p => {
                    if (p.value != null) {
                        const dot = '<span style="display:inline-block;width:8px;height:8px;border-radius:50%;background:' + p.color + ';margin-right:4px"></span>';
                        html += '<div style="display:flex;justify-content:space-between;gap:12px">' +
                            '<span>' + dot + p.seriesName + '</span>' +
                            '<span style="font-weight:bold;font-family:monospace">' + p.value + ' 家</span></div>';
                    }
                });
                return html;
            },
        },
        series: [
            {
                name: 'count_250y', type: 'line', data: count250y,
                lineStyle: { color: '#38bdf8', width: 2 },
                itemStyle: { color: '#38bdf8' },
                symbol: 'none',
                areaStyle: { color: new echarts.graphic.LinearGradient(0,0,0,1,
                    [{offset:0, color: '#38bdf840'},{offset:1, color: '#38bdf805'}]) },
            },
            {
                name: 'MA10', type: 'line', data: ma10,
                lineStyle: { color: '#f59e0b', width: 1.5, type: 'dashed' },
                itemStyle: { color: '#f59e0b' },
                symbol: 'none',
                markPoint: { data: [] },
            },
        ],
    });

    // width_50 chart
    const widthDom = document.getElementById('chartWidth50');
    if (chartWidth50Instance) chartWidth50Instance.dispose();
    chartWidth50Instance = echarts.init(widthDom);
    chartWidth50Instance.setOption({
        ...chartOpts(width50, 'width_50', '#a78bfa', null, v => v.toFixed(1) + '%'),
        tooltip: {
            ...crosshairTooltip,
            formatter: function(params) {
                const date = params[0]?.axisValue || '';
                let html = '<div style="font-size:10px;color:#94a3b8;margin-bottom:4px">' + date + '</div>';
                params.forEach(p => {
                    if (p.value != null) {
                        const dot = '<span style="display:inline-block;width:8px;height:8px;border-radius:50%;background:' + p.color + ';margin-right:4px"></span>';
                        html += '<div style="display:flex;justify-content:space-between;gap:12px">' +
                            '<span>' + dot + p.seriesName + '</span>' +
                            '<span style="font-weight:bold;font-family:monospace">' + p.value.toFixed(1) + '%</span></div>';
                    }
                });
                return html;
            },
        },
        series: [
            {
                name: 'width_50', type: 'line', data: width50,
                lineStyle: { color: '#a78bfa', width: 2 },
                itemStyle: { color: '#a78bfa' },
                symbol: 'none',
                areaStyle: { color: new echarts.graphic.LinearGradient(0,0,0,1,
                    [{offset:0, color: '#a78bfa40'},{offset:1, color: '#a78bfa05'}]) },
            },
            {
                name: 'MA10', type: 'line', data: widthMa10,
                lineStyle: { color: '#f59e0b', width: 1.5, type: 'dashed' },
                itemStyle: { color: '#f59e0b' },
                symbol: 'none',
                markPoint: { data: [] },
            },
        ],
    });
}

// ── 1B-extra: 两市成交额趋势（MA10） ───────────────────
function renderAmountChart(amountHistory, selectedDate) {
    const dom = document.getElementById('chartTotalAmount');
    const labelEl = document.getElementById('totalAmountToday');
    if (!amountHistory || amountHistory.length < 5) {
        dom.innerHTML = '<div class="flex items-center justify-center h-full text-slate-600 text-xs">历史数据不足，趋势图将在数据积累后显示</div>';
        return;
    }
    const dates = amountHistory.map(d => d.date);
    const amounts = amountHistory.map(d => d.amount);

    // 计算 MA10
    const calcMA = (arr, n) => {
        const result = [];
        for (let i = 0; i < arr.length; i++) {
            if (i < n - 1) { result.push(null); continue; }
            let sum = 0;
            for (let j = i - n + 1; j <= i; j++) sum += arr[j];
            result.push(+(sum / n).toFixed(0));
        }
        return result;
    };
    const ma10 = calcMA(amounts, 10);

    const lastIdx = amounts.length - 1;
    const todayAmt = amounts[lastIdx];
    const todayMA10 = ma10[lastIdx];
    const actualDate = dates[lastIdx] || selectedDate || '';
    // 格式化成交额：万/万亿
    const fmtAmt = (v) => (v == null || !Number.isFinite(Number(v))) ? '—' : (Number(v) >= 10000 ? (Number(v) / 10000).toFixed(1) + '万亿' : Number(v).toFixed(0) + '亿');
    const dateLabel = actualDate ? (actualDate.slice(4, 6) + '/' + actualDate.slice(6, 8)) : '今日';
    labelEl.textContent = dateLabel + ': ' + fmtAmt(todayAmt)
        + (todayMA10 != null ? '  MA10: ' + fmtAmt(todayMA10) : '');

    if (chartAmountInstance) chartAmountInstance.dispose();
    chartAmountInstance = echarts.init(dom);

    const dataMax = Math.max(...amounts.filter(v => v != null), 1);
    const raw = dataMax / 4;
    const mag = Math.pow(10, Math.floor(Math.log10(raw)));
    const yInterval = Math.ceil(raw / mag) * mag;
    const yMax = yInterval * 4;
    const dataLen = dates.length;
    const zoomStart = Math.max(0, Math.floor((1 - 20 / dataLen) * 100));

    chartAmountInstance.setOption({
        grid: { top: 15, right: 6, bottom: 25, left: 42 },
        xAxis: {
            type: 'category', data: dates,
            axisLine: { lineStyle: { color: '#475569' } },
            axisLabel: { color: '#94a3b8', fontSize: 10, rotate: 30,
                formatter: formatAxisDate },
        },
        yAxis: {
            type: 'value', min: 0, max: yMax, interval: yInterval,
            axisLine: { lineStyle: { color: '#475569' } },
            axisLabel: { color: '#94a3b8', fontSize: 10, formatter: v => v >= 10000 ? (v/10000).toFixed(1) + '万亿' : v + '亿' },
            splitLine: { lineStyle: { color: '#1e293b' } },
        },
        dataZoom: [{ type: 'inside', start: zoomStart, end: 100 }],
        series: [
            {
                name: '成交额', type: 'line', data: amounts,
                lineStyle: { color: '#f59e0b', width: 2 },
                itemStyle: { color: '#f59e0b' },
                symbol: 'none',
                areaStyle: { color: new echarts.graphic.LinearGradient(0,0,0,1,
                    [{offset:0, color: '#f59e0b40'},{offset:1, color: '#f59e0b05'}]) },
            },
            {
                name: 'MA10', type: 'line', data: ma10,
                lineStyle: { color: '#38bdf8', width: 1.5, type: 'dashed' },
                itemStyle: { color: '#38bdf8' },
                symbol: 'none',
            },
        ],
        tooltip: {
            trigger: 'axis',
            axisPointer: {
                type: 'cross',
                crossStyle: { color: '#475569' },
                lineStyle: { color: '#475569', type: 'dashed' },
                label: { backgroundColor: '#334155', color: '#e2e8f0', fontSize: 10 },
            },
            backgroundColor: 'rgba(15,23,42,0.92)',
            borderColor: '#334155',
            borderWidth: 1,
            textStyle: { color: '#e2e8f0', fontSize: 11 },
            padding: [6, 10],
            formatter: function(params) {
                const date = params[0]?.axisValue || '';
                let html = '<div style="font-size:10px;color:#94a3b8;margin-bottom:4px">' + date + '</div>';
                params.forEach(p => {
                    if (p.value != null) {
                        const dot = '<span style="display:inline-block;width:8px;height:8px;border-radius:50%;background:' + p.color + ';margin-right:4px"></span>';
                        html += '<div style="display:flex;justify-content:space-between;gap:12px">' +
                            '<span>' + dot + p.seriesName + '</span>' +
                            '<span style="font-weight:bold;font-family:monospace">' + fmtAmt(p.value) + '</span></div>';
                    }
                });
                return html;
            },
        },
    });
}


// ── Modal 打开 / 关闭 ───────────────────────────────────
let modalCharts = {};
let _openingKlineTs = null;  // 重入防护：记录正在打开的 ts_code
let _klineSource = 'signals'; // 信号池进入 K 线弹窗

async function openKlineModal(tsCode, signalData = null, signalDate = null) {
    // 清除全屏状态
    document.getElementById('klineModal').classList.remove('kline-fs');
    // 重入防护：如果正在打开同一只股票，跳过（防止 hashchange 触发重复调用）
    if (_openingKlineTs === tsCode) return;

    let signal = signalData || null;
    // 统一 signalDate 格式为 YYYYMMDD
    const normSignalDateParam = signalDate ? signalDate.replace(/-/g, '') : null;
    // 有 signalDate 时优先按 code+date 精确匹配（支持同票多信号，如追踪池历史日期）
    if (!signal && normSignalDateParam) {
        signal = (allData?.signals || []).find(s => s.ts_code === tsCode && s.date === normSignalDateParam) || null;
    }
    // 兜底：按 code 匹配首个信号（信号池场景 / 无 signalDate 的 hash 进入）
    if (!signal) {
        signal = (allData?.signals || []).find(s => s.ts_code === tsCode) || null;
    }
    if (!signal) { _openingKlineTs = null; return; }

    // 标记正在打开（后续异步操作会检查此标记，防止被覆盖）
    _openingKlineTs = tsCode;
    // 信号触发日统一归一化为 YYYYMMDD（数据源可能返回 YYYY-MM-DD 或 YYYYMMDD）
    const rawSignalDate = signalDate || signal.date || document.getElementById('datePicker').value;
    const effectiveSignalDate = rawSignalDate ? rawSignalDate.replace(/-/g, '') : '';
    const currentDate = document.getElementById('datePicker').value.replace(/-/g, '');
    // 信号日≠当日时，显示提示（不管从哪个池子进入）
    const hintEl = document.getElementById('signalDateHint');
    if (effectiveSignalDate && effectiveSignalDate !== currentDate) {
        hintEl.textContent = `以下为 ${effectiveSignalDate.slice(4,6)}/${effectiveSignalDate.slice(6,8)} 信号日分析内容，非当日`;
        hintEl.classList.remove('hidden');
    } else {
        hintEl.classList.add('hidden');
    }

    // ── 静态内容立即填充（数据已在内存） ──
    document.getElementById('modalStockName').textContent = signal.name;
    document.getElementById('modalStockCode').textContent = tsCode;
    // 全屏信息条同步填充
    document.getElementById('fsStockName').textContent = signal.name;
    document.getElementById('fsStockCode').textContent = tsCode;
    document.getElementById('fsStockDate').textContent = effectiveSignalDate.slice(0,4) + '-' + effectiveSignalDate.slice(4,6) + '-' + effectiveSignalDate.slice(6,8);
    const sdEl = document.getElementById('modalSignalDate');
    sdEl.textContent = '⚡信号日 ' + effectiveSignalDate.slice(4,6) + '-' + effectiveSignalDate.slice(6,8);
    sdEl.classList.remove('hidden');

    const priceEl = document.getElementById('modalStockPrice');
    const chgEl = document.getElementById('modalStockChange');
    // 价格/涨跌先留空，等 K 线数据加载后用最新一天填充
    priceEl.textContent = '—';
    chgEl.textContent = '';

    renderModalEssays(signal);
    switchTab('essay');

    // ── MA10 黄金坑策略信息条 ──
    const ma10InfoEl = document.getElementById('ma10StrategyInfo');
    const ma10TextEl = document.getElementById('ma10StrategyText');
    if (signal.strategy === 'ma10_golden_pit') {
        const flagpole = signal.flagpole_gain != null && Number.isFinite(Number(signal.flagpole_gain)) ? Number(signal.flagpole_gain).toFixed(1) + '%' : '—';
        const ma10Ratio = fmtNum(signal.ma10_ratio, 3);
        const volRatio = signal.vol_ratio_to_ma5 != null && Number.isFinite(Number(signal.vol_ratio_to_ma5)) ? Number(signal.vol_ratio_to_ma5).toFixed(2) + '倍' : '—';
        ma10TextEl.textContent = `旗杆 ${flagpole} | 回踩MA10 ${ma10Ratio} | 缩量至${volRatio}`;
        ma10InfoEl.classList.remove('hidden');
    } else {
        ma10InfoEl.classList.add('hidden');
    }

    // ── 隐藏 tab 面板 + 全屏显示 + 更新 URL hash ──
    // CSS body.kline-open .tab-panel { display: none !important } 自动隐藏内容
    document.body.classList.add('kline-open');
    document.getElementById('klineModal').classList.remove('hidden');
    document.body.style.overflow = 'hidden';
    // 在 modal 显示后再设 hash（避免 hashchange 在 modal 隐藏时触发重复 openKlineModal）
    // 多信号股票必须在 hash 里带上 signalDate，否则刷新后会丢失历史信号日上下文
    let hashStr = '#kline=' + encodeURIComponent(tsCode);
    if (effectiveSignalDate) hashStr += '&date=' + encodeURIComponent(effectiveSignalDate);
    if (window.location.hash !== hashStr) {
        window.location.hash = hashStr;
    }
    const container = document.getElementById('tvStockChart');
    container.innerHTML = '<div class="flex items-center justify-center h-64"><div class="animate-pulse text-slate-500 text-sm">K线加载中...</div></div>';
    document.getElementById('tvLegendRow1').textContent = '';
    document.getElementById('tvLegendRow2').textContent = '';

    // ── 异步加载 K 线数据 + 追踪买点 ──
    let kd = null;
    try {
        kd = await fetchKlineData(tsCode);
    } catch (e) {
        console.warn('[AlphaRadar] fetchKlineData 异常:', e.message);
    }

    // 检查是否已被新调用覆盖（用户可能已切换到其他股票）
    if (_openingKlineTs !== tsCode) return;

    if (kd && kd.dates && kd.dates.length < 20) {
        console.warn('[AlphaRadar] 离线 K线仅 ' + kd.dates.length + ' 天，数据不足');
        kd = null;
    }

    if (!kd) {
        container.innerHTML = '<div class="flex items-center justify-center h-64 text-slate-500 text-sm">无离线数据<br>请先运行管线</div>';
        document.getElementById('tvLegendRow1').textContent = '无数据';
        document.getElementById('tvLegendRow2').textContent = '';
        // 失败时清除锁，允许重试
        _openingKlineTs = null;
    } else {
        // 价格/涨跌由 renderStockChart → setLegend(lastIdx) 统一更新
        requestAnimationFrame(() => {
            // 再次检查：渲染时可能已被覆盖
            if (_openingKlineTs !== tsCode) return;
            renderStockChart(kd, effectiveSignalDate);
        });
    }
}

function closeKlineModal() {
    _openingKlineTs = null;  // 清除重入锁
    document.getElementById('klineModal').classList.add('hidden');
    document.body.style.overflow = '';
    document.body.classList.remove('kline-open');
    // tab-panel 由 CSS 自动恢复，无需手动操作 main
    // 清除 hash（不触发 hashchange 的重复关闭）
    history.replaceState(null, '', window.location.pathname + window.location.search);
    if (modalCharts.tvChart) { try { modalCharts.tvChart.dispose(); } catch(e) {} }
    modalCharts = {};
    // 恢复后 ECharts 容器尺寸可能错乱，延迟触发 resize
    setTimeout(() => {
        if (chartCount250yInstance) chartCount250yInstance.resize();
        if (chartWidth50Instance) chartWidth50Instance.resize();
        if (chartAmountInstance) chartAmountInstance.resize();
    }, 150);
}

// ── K 线页滑动切换股票 ────────────────────────────────
(() => {
    const modal = document.getElementById('klineModal');
    const panel = modal.querySelector('.modal-panel');
    let swipeX = 0, swipeY = 0, swipeOnChart = false;
    modal.addEventListener('touchstart', e => {
        const chart = document.getElementById('tvStockChart');
        swipeOnChart = chart && chart.contains(e.target);
        if (swipeOnChart) return;
        swipeX = e.touches[0].clientX;
        swipeY = e.touches[0].clientY;
    }, { passive: true });
    modal.addEventListener('touchend', e => {
        if (swipeOnChart || modal.classList.contains('hidden')) return;
        swipeOnChart = false;
        const dx = e.changedTouches[0].clientX - swipeX;
        const dy = e.changedTouches[0].clientY - swipeY;
        if (Math.abs(dx) < 50 || Math.abs(dx) < Math.abs(dy)) return;
        const swipeList = (allData?.signals || []).slice().sort((a, b) => (b.amount || 0) - (a.amount || 0));
        if (swipeList.length < 2) return;
        const idx = swipeList.findIndex(s => s.ts_code === _openingKlineTs);
        if (idx < 0) return;
        const next = dx < 0 ? (idx + 1) % swipeList.length : (idx - 1 + swipeList.length) % swipeList.length;
        const nextItem = swipeList[next];
        // 滑动动画：先清除重入锁，确保 openKlineModal 不会被拦截
        _openingKlineTs = null;
        panel.style.transition = 'transform 0.2s ease-out';
        panel.style.transform = 'translateX(' + (dx < 0 ? '-60px' : '60px') + ')';
        panel.style.opacity = '0.4';
        setTimeout(() => {
            panel.style.transition = 'none';
            panel.style.transform = '';
            panel.style.opacity = '';
            openKlineModal(nextItem.ts_code);
        }, 180);
    });
})();

function switchTab(name) {
    // V3.16: 仅保留研报内容；兼容历史入参自动收敛
    if (name === 'ai' || name === 'chat') name = 'essay';
    const tabEl = document.getElementById('tab-' + name);
    if (tabEl) tabEl.classList.remove('hidden');
    const btn = document.getElementById('tabBtnEssay');
    if (btn) btn.classList.add('active');
}

// ESC 关闭
window.addEventListener('keydown', e => {
    if (e.key === 'Escape') {
        const modal = document.getElementById('klineModal');
        if (modal && modal.classList.contains('kline-fs')) {
            toggleKlineFs();
        } else {
            closeKlineModal();
        }
    }
});

// ── K线图全屏切换 ────────────────────────────────
function toggleKlineFs() {
    const modal = document.getElementById('klineModal');
    modal.classList.toggle('kline-fs');
    if (modalCharts.tvChart) {
        setTimeout(() => modalCharts.tvChart.resize(), 120);
    }
}

// ── 统一 K 线图渲染（ECharts）──────────────────────────────
function renderStockChart(kd, signalDate) {
    const container = document.getElementById('tvStockChart');
    container.innerHTML = '';
    if (modalCharts.tvChart) { try { modalCharts.tvChart.dispose(); } catch(e) {} }

    const dates = kd.dates.map(d => d.slice(0,4) + '-' + d.slice(4,6) + '-' + d.slice(6,8));
    const ohlc = kd.klines.map(k => [k[0], k[1], k[2], k[3]]);  // [open, close, low, high]
    const vols  = kd.volumes;
    const rs    = kd.rsValues;

    // 信号日标记（兼容 YYYYMMDD / YYYY-MM-DD 两种输入）
    const normSignalDate = signalDate ? signalDate.replace(/-/g, '') : null;
    const sigDate = normSignalDate ? normSignalDate.slice(0,4)+'-'+normSignalDate.slice(4,6)+'-'+normSignalDate.slice(6,8) : null;
    const sigIdx  = sigDate ? dates.indexOf(sigDate) : -1;

    const chart = echarts.init(container, null, { renderer: 'canvas' });
    modalCharts.tvChart = chart;

    const option = {
        backgroundColor: '#0f172a',
        textStyle: { color: '#94a3b8', fontSize: 10 },
        grid: [
            { left: 12, right: 12, top: 12,  height: '55%' },
            { left: 12, right: 12, top: '60%', height: '12%' },
            { left: 12, right: 12, top: '75%', height: '12%' },
        ],
        xAxis: [
            { gridIndex: 0, type: 'category', data: dates, axisLine: { lineStyle: { color: '#334155' } },
              axisLabel: { show: false }, axisTick: { show: false }, splitLine: { show: false } },
            { gridIndex: 1, type: 'category', data: dates, axisLine: { lineStyle: { color: '#334155' } },
              axisLabel: { show: false }, axisTick: { show: false }, splitLine: { show: false } },
            { gridIndex: 2, type: 'category', data: dates, axisLine: { lineStyle: { color: '#334155' } },
              axisLabel: { color: '#64748b', fontSize: 9, rotate: 0, margin: 2 }, axisTick: { show: false } },
        ],
        yAxis: [
            // K-line 价格轴：inside=true 标签内嵌左侧
            { gridIndex: 0, type: 'value', scale: true, position: 'left', splitNumber: 4,
              splitLine: { lineStyle: { color: '#1e293b' } },
              axisLabel: { inside: true, color: '#94a3b8', fontSize: 10,
                formatter: v => v.toFixed(v >= 10 ? 1 : 2) },
              axisLine: { show: false }, axisTick: { show: false } },
            // 成交量轴（隐藏）
            { gridIndex: 1, type: 'value', axisLabel: { show: false }, splitLine: { show: false },
              axisLine: { show: false }, axisTick: { show: false } },
            // RS 轴（隐藏）
            { gridIndex: 2, type: 'value', axisLabel: { show: false }, splitLine: { show: false },
              axisLine: { show: false }, axisTick: { show: false } },
        ],
        dataZoom: [
            { type: 'inside', xAxisIndex: [0,1,2], start: 75, end: 100, minSpan: 10, moveOnMouseMove: false, moveOnMouseWheel: false },
            { type: 'slider', xAxisIndex: [0,1,2], start: 75, end: 100, minSpan: 10,
              height: 18, bottom: 0, borderColor: 'transparent', backgroundColor: '#1e293b',
              fillerColor: 'rgba(56,189,248,0.15)', handleStyle: { color: '#38bdf8', borderColor: '#38bdf8' },
              moveHandleStyle: { color: '#475569' }, emphasis: { handleStyle: { color: '#38bdf8' }, moveHandleStyle: { color: '#64748b' } },
              dataBackground: { lineStyle: { color: '#334155' }, areaStyle: { color: '#1e293b' } },
              selectedDataBackground: { lineStyle: { color: '#38bdf8' }, areaStyle: { color: 'rgba(56,189,248,0.1)' } },
              textStyle: { color: '#64748b', fontSize: 9 } },
        ],
        tooltip: { trigger: 'axis', show: false },
        series: [
            // K线
            { name: 'K线', type: 'candlestick', xAxisIndex: 0, yAxisIndex: 0, data: ohlc, clip: false,
              itemStyle: { color: '#ef4444', color0: '#22c55e', borderColor: '#ef4444', borderColor0: '#22c55e' },
              markPoint: (() => {
                  const pts = [];
                  // 信号日标记
                  if (sigIdx >= 0) {
                      pts.push({ name: '信号', coord: [sigIdx, ohlc[sigIdx][1]],
                          symbol: 'pin', symbolSize: 20, z: 10,
                          itemStyle: { color: '#f59e0b' },
                          label: { show: true, position: 'top', color: '#f59e0b', fontSize: 10, formatter: '信号' } });
                  } else if (normSignalDate) {
                      console.warn('[AlphaRadar] 信号日标记未找到:', normSignalDate, '可用日期范围:', dates[0], '...', dates[dates.length-1]);
                  }
                  return pts.length > 0 ? { symbol: 'pin', symbolSize: 20, data: pts } : undefined;
              })() },
            // MA5
            { name: 'MA5', type: 'line', xAxisIndex: 0, yAxisIndex: 0,
              data: kd.ma5, lineStyle: { color: '#f59e0b', width: 1 }, symbol: 'none', silent: true },
            // MA10
            { name: 'MA10', type: 'line', xAxisIndex: 0, yAxisIndex: 0,
              data: kd.ma10, lineStyle: { color: '#a78bfa', width: 1 }, symbol: 'none', silent: true },
            // MA20
            { name: 'MA20', type: 'line', xAxisIndex: 0, yAxisIndex: 0,
              data: kd.ma20, lineStyle: { color: '#38bdf8', width: 1 }, symbol: 'none', silent: true },
            // 成交量
            { name: '成交量', type: 'bar', xAxisIndex: 1, yAxisIndex: 1, data: vols.map((v, i) => ({
                value: v,
                itemStyle: { color: ohlc[i][1] >= ohlc[i][0] ? '#ef444480' : '#22c55e80' }
            })) },
            // RS
            { name: 'RS', type: 'line', xAxisIndex: 2, yAxisIndex: 2,
              data: rs, lineStyle: { color: '#f472b6', width: 2 }, symbol: 'none',
              markLine: { silent: true, symbol: 'none',
                lineStyle: { color: '#64748b', type: 'solid', width: 1 },
                data: [{ yAxis: 0, label: { show: false } }] } },
        ],
    };
    chart.setOption(option);

    // ── 纯 CSS 十字光标竖线 + Legend 联动 ──
    let crossLine = container.querySelector('.crosshair-line');
    if (!crossLine) { crossLine = document.createElement('div'); crossLine.className = 'crosshair-line'; container.appendChild(crossLine); }
    chart.getZr().on('mousemove', function(e) {
        crossLine.style.left = e.offsetX + 'px';
        crossLine.style.display = 'block';
        const pt = [e.offsetX, e.offsetY];
        for (const gi of [0, 1, 2]) {
            if (chart.containPixel({ gridIndex: gi }, pt)) {
                const xv = chart.convertFromPixel({ gridIndex: gi }, pt)[0];
                if (xv != null) { setLegend(Math.round(xv)); }
                break;
            }
        }
    });
    chart.getZr().on('mouseout', function() {
        crossLine.style.display = 'none';
        setLegend(lastIdx);
    });

    // ── Legend
    const legendEl1 = document.getElementById('tvLegendRow1');
    const legendEl2 = document.getElementById('tvLegendRow2');
    const lastIdx = kd.dates.length - 1;

    function fmtLegend(idx) {
        const c = kd.klines[idx];
        const d = kd.dates[idx];
        const dateStr = `${d.slice(0,4)}-${d.slice(4,6)}-${d.slice(6,8)}`;
        const prevClose = idx > 0 ? kd.klines[idx-1][1] : c[0];
        const pct = prevClose ? ((c[1] - prevClose) / prevClose * 100) : 0;
        const pctStr = (pct >= 0 ? '+' : '') + pct.toFixed(2) + '%';
        const pctCls = pct >= 0 ? 'text-up' : 'text-down';
        const closeCls = c[1] >= c[0] ? 'text-up' : 'text-down';
        const chgAmt = c[1] - prevClose;
        const amtStr = (chgAmt >= 0 ? '+' : '') + chgAmt.toFixed(2);
        // Row1: 开高低 + RS
        let row1 = `开 <span class="text-white">${fmtNum(c[0], 2)}</span>  `;
        row1 += `高 <span class="text-up">${fmtNum(c[3], 2)}</span>  `;
        row1 += `低 <span class="text-down">${fmtNum(c[2], 2)}</span>`;
        if (kd.rsValues[idx] != null) row1 += `  RS <span class="text-pink-400">${fmtNum(kd.rsValues[idx], 2)}</span>`;
        // Row2: 均线+量（明确标注万手）
        let row2 = '';
        if (kd.ma5[idx] != null)  row2 += `MA5 <span class="text-amber-400">${fmtNum(kd.ma5[idx], 2)}</span>  `;
        if (kd.ma10[idx] != null) row2 += `MA10 <span class="text-violet-400">${fmtNum(kd.ma10[idx], 2)}</span>  `;
        if (kd.ma20[idx] != null) row2 += `MA20 <span class="text-sky-400">${fmtNum(kd.ma20[idx], 2)}</span>`;
        if (kd.volumes[idx] != null) row2 += `  量 <span class="text-slate-400">${(Number(kd.volumes[idx]) / 10000).toFixed(1)}万手</span>`;
        return { row1, row2, close: c[1], closeCls, chgAmt, amtStr, pctStr, pctCls };
    }
    function setLegend(idx) {
        const data = fmtLegend(idx);
        legendEl1.innerHTML = data.row1; legendEl2.innerHTML = data.row2;
        const dateLabel = document.getElementById('tvDateLabel');
        if (dateLabel) dateLabel.textContent = kd.dates[idx].slice(0,4) + '-' + kd.dates[idx].slice(4,6) + '-' + kd.dates[idx].slice(6,8);
        // 顶部标题：收盘价 + 涨跌额/涨跌幅 跟随十字光标
        const priceEl = document.getElementById('modalStockPrice');
        const chgEl = document.getElementById('modalStockChange');
        if (priceEl && chgEl) {
            priceEl.textContent = data.close.toFixed(2);
            priceEl.className = 'text-lg font-bold font-mono ' + (data.closeCls === 'text-up' ? 'text-up' : 'text-down');
            chgEl.textContent = `${data.amtStr} (${data.pctStr})`;
            chgEl.className = 'text-sm font-mono ' + data.pctCls;
        }
        // 全屏信息条同步
        const fsName = document.getElementById('fsStockName');
        if (fsName) fsName.textContent = `${document.getElementById('modalStockName').textContent}  ${data.close.toFixed(2)}  ${data.amtStr} (${data.pctStr})`;
    }
    setLegend(lastIdx);
}

