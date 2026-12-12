// AlphaRadar V3.18 - 页面渲染、筛选与交互主模块

// ── 雪球大V AI 摘要 ─────────────────────────────────────────
let _xueqiuLoaded = false;
let _xueqiuDates = []; // [{ date, users:[], selectedIdx }]

function formatXueqiuDateLabel(raw) {
    if (!raw) return '—';
    const s = String(raw);
    // 兼容 2026-06-26 与 20260626
    if (s.length === 8 && /^\d{8}$/.test(s)) {
        return `${s.slice(4, 6)}/${s.slice(6, 8)}`;
    }
    return `${s.slice(5, 7)}/${s.slice(8, 10)}`;
}

async function loadXueqiuSummaries() {
    const listEl = document.getElementById('xueqiuList');
    const loadingEl = document.getElementById('xueqiuLoading');
    const emptyEl = document.getElementById('xueqiuEmpty');
    const dateEl = document.getElementById('xueqiuDate');
    if (!listEl) return;

    if (!currentReportRaw) {
        loadingEl.classList.add('hidden');
        emptyEl.textContent = '暂无大V摘要';
        emptyEl.classList.remove('hidden');
        return;
    }

    const rows = currentReportRaw.xueqiu_summaries || [];
    loadingEl.classList.add('hidden');
    if (rows.length === 0) {
        _xueqiuDates = [];
        listEl.innerHTML = '';
        emptyEl.textContent = '暂无大V摘要';
        emptyEl.classList.remove('hidden');
        dateEl.textContent = formatXueqiuDateLabel(currentReportRaw.date);
        return;
    }
    _xueqiuDates = [{
        date: currentReportRaw.date,
        users: rows,
        selectedIdx: 0,
    }];
    renderXueqiuDateCards();
    _xueqiuLoaded = true;
    dateEl.textContent = formatXueqiuDateLabel(currentReportRaw.date);
}

function renderXueqiuDateCards() {
    const listEl = document.getElementById('xueqiuList');
    const emptyEl = document.getElementById('xueqiuEmpty');
    if (!listEl) return;

    if (_xueqiuDates.length === 0) {
        listEl.innerHTML = '';
        emptyEl.classList.remove('hidden');
        return;
    }

    emptyEl.classList.add('hidden');

    listEl.innerHTML = _xueqiuDates.map((group, dateIdx) => {
        const totalPosts = group.users.reduce((s, r) => s + (r.post_count || 0), 0);
        const dateLabel = formatXueqiuDateLabel(group.date);
        const selectedUser = group.users[group.selectedIdx];
        // 卡片时间取该日期下所有摘要的最晚生成时间，作为整个批次更新时间
        const latestGen = group.users
            .map(u => u.generated_at || '')
            .filter(Boolean)
            .sort((a, b) => a.localeCompare(b))
            .pop() || '';

        const tabsHtml = group.users.map((u, ui) => {
            const activeCls = ui === group.selectedIdx ? 'active' : '';
            return `<button class="xueqiu-user-tab ${activeCls}" onclick="switchXueqiuUser(${dateIdx}, ${ui})">${escapeHtml(u.user_name || u.user_id)}</button>`;
        }).join('');

        return `
        <div class="xueqiu-date-card" data-date-idx="${dateIdx}">
            <div class="xueqiu-date-header flex items-center justify-between">
                <div class="flex items-center gap-2">
                    <span class="text-sm font-bold text-slate-200">${escapeHtml(dateLabel)}</span>
                    <span class="text-[10px] px-1.5 py-0.5 rounded bg-slate-700/50 text-slate-400">${group.users.length}位大V · ${totalPosts}条</span>
                </div>
                <span class="text-[10px] text-slate-500 font-mono">${escapeHtml(latestGen.replace('T', ' ').substring(0, 16))} 生成</span>
            </div>
            <div class="xueqiu-user-tabs">${tabsHtml}</div>
            <div class="xueqiu-user-content" id="xqContent${dateIdx}">
                ${renderXueqiuUserHtml(selectedUser)}
            </div>
        </div>`;
    }).join('');
}

function renderXueqiuUserHtml(row) {
    if (!row) return '<div class="text-slate-500 text-sm">暂无数据</div>';
    const summary = (row.summary || '暂无摘要').trim();
    const keyPoints = parseJsonArray(row.key_points);
    const pointsHtml = keyPoints.length > 0
        ? `<div class="mt-2 flex flex-wrap">${
            keyPoints.map(p => `<span class="key-point">${escapeHtml(p)}</span>`).join('')
          }</div>`
        : '';
    return `
        <div class="flex items-center gap-2 mb-1.5">
            <span class="text-[10px] px-1.5 py-0.5 rounded bg-slate-700/50 text-slate-400">${row.post_count || 0} 条动态</span>
        </div>
        <div class="text-sm text-slate-200 leading-relaxed">${escapeHtml(summary)}</div>
        ${pointsHtml}`;
}

function switchXueqiuUser(dateIdx, userIdx) {
    if (dateIdx < 0 || dateIdx >= _xueqiuDates.length) return;
    const group = _xueqiuDates[dateIdx];
    if (userIdx < 0 || userIdx >= group.users.length || userIdx === group.selectedIdx) return;

    group.selectedIdx = userIdx;
    const card = document.querySelector(`.xueqiu-date-card[data-date-idx="${dateIdx}"]`);
    if (!card) return;

    // 更新标签激活态
    card.querySelectorAll('.xueqiu-user-tab').forEach((tab, idx) => {
        tab.classList.toggle('active', idx === userIdx);
    });

    // 更新内容区
    const contentEl = document.getElementById(`xqContent${dateIdx}`);
    if (contentEl) {
        contentEl.innerHTML = renderXueqiuUserHtml(group.users[userIdx]);
    }

}

// ── 大V 卡片内左右滑动切换用户 ──────────────────────────────
function setupXueqiuSwipe() {
    const listEl = document.getElementById('xueqiuList');
    if (!listEl) return;

    let startX = 0, startY = 0;
    listEl.addEventListener('touchstart', e => {
        const content = e.target.closest('.xueqiu-user-content');
        if (!content) return;
        startX = e.touches[0].clientX;
        startY = e.touches[0].clientY;
    }, { passive: true });

    listEl.addEventListener('touchend', e => {
        const content = e.target.closest('.xueqiu-user-content');
        if (!content) return;
        const dx = e.changedTouches[0].clientX - startX;
        const dy = e.changedTouches[0].clientY - startY;
        if (Math.abs(dx) < 50 || Math.abs(dx) < Math.abs(dy)) return;

        const card = content.closest('.xueqiu-date-card');
        if (!card) return;
        const dateIdx = parseInt(card.dataset.dateIdx, 10);
        const group = _xueqiuDates[dateIdx];
        if (!group) return;

        e.stopPropagation();
        if (dx < 0 && group.selectedIdx < group.users.length - 1) {
            switchXueqiuUser(dateIdx, group.selectedIdx + 1);
        } else if (dx > 0 && group.selectedIdx > 0) {
            switchXueqiuUser(dateIdx, group.selectedIdx - 1);
        }
    });
}
setupXueqiuSwipe();


// ── 渲染 ─────────────────────────────────────────────────
function renderAll(data) {
    allData = data;
    renderPipelineInfo(data);
    renderCockpit(data.traffic, data.indices, data.style);
    renderBreadthCharts(data.breadth, currentDate);
    renderAmountChart(data.amountHistory, currentDate);
    renderMarketSummary(data.market_summary);
    renderTop100Continuity(data.top100_continuity, data.theme_clusters);
    renderWarRoom(parseThemeClusters(data.theme_clusters));
    renderSignalFeedback(data.signal_feedback, data.traffic);
    renderSignalPoolSummary(data.signal_pool_summary);
    renderSignalPool(data.signals);
}

// ── 底部 Tab 切换 ──────────────────────────────────────
let _currentMainTab = '大盘';
function switchMainTab(name) {
    if (name === _currentMainTab) return;
    // 如果正在看 K 线，先关闭
    if (!document.getElementById('klineModal').classList.contains('hidden')) {
        closeKlineModal();
    }
    // 隐藏所有 tab-panel
    document.querySelectorAll('.tab-panel').forEach(p => p.classList.remove('active'));
    // 显示目标 panel
    const panel = document.getElementById('tab-' + name);
    if (panel) panel.classList.add('active');
    // 更新底部栏选中态
    document.querySelectorAll('.nav-tab').forEach(b => b.classList.remove('active'));
    const btn = document.querySelector(`.nav-tab[data-tab="${name}"]`);
    if (btn) btn.classList.add('active');
    _currentMainTab = name;
    // 切回大盘时 resize 图表
    if (name === '大盘') {
        setTimeout(() => {
            if (chartCount250yInstance) chartCount250yInstance.resize();
            if (chartWidth50Instance) chartWidth50Instance.resize();
            if (chartAmountInstance) chartAmountInstance.resize();
        }, 100);
    }
    // 切换到大V Tab 时加载数据
    if (name === '大V') {
        loadXueqiuSummaries();
    }
}

// ── 滑动切换 Tab ──────────────────────────────────────
(() => {
    const tabs = ['大盘', '主线', '选股', '大V'];
    let startX = 0, startY = 0;
    let swipeBlocked = false;

    document.querySelector('main').addEventListener('touchstart', e => {
        startX = e.touches[0].clientX;
        startY = e.touches[0].clientY;
        // 检测触摸点是否在可水平滚动的区域内，若是则阻止Tab滑动
        swipeBlocked = false;
        let el = e.target;
        while (el && el !== document.body) {
            const style = window.getComputedStyle(el);
            if ((style.overflowX === 'auto' || style.overflowX === 'scroll') && el.scrollWidth > el.clientWidth + 2) {
                swipeBlocked = true; break;
            }
            // ECharts 图表或任何 glass-card 内的内容区域（趋势图/卡片流/表格）
            if (el.classList.contains('glass-card') || el.closest?.('.glass-card')) {
                swipeBlocked = true; break;
            }
            el = el.parentElement;
        }
    }, { passive: true });

    document.querySelector('main').addEventListener('touchend', e => {
        if (swipeBlocked) return;
        const dx = e.changedTouches[0].clientX - startX;
        const dy = e.changedTouches[0].clientY - startY;
        if (Math.abs(dx) < 50 || Math.abs(dx) < Math.abs(dy)) return;
        const idx = tabs.indexOf(_currentMainTab);
        if (dx < 0 && idx < tabs.length - 1) switchMainTab(tabs[idx + 1]);
        else if (dx > 0 && idx > 0) switchMainTab(tabs[idx - 1]);
    });
})();

// ── 管线信息 ────────────────────────────────────────────
function renderPipelineInfo(data) {
    document.getElementById('pipelineTime').textContent =
        '管线: ' + (data.pipeline?.run_time || '—');

    const statusDot = document.getElementById('statusDot');
    const statusText = document.getElementById('statusText');

    if (!data._isExact) {
        statusDot.className = 'w-1.5 h-1.5 rounded-full bg-amber-500 pulse-dot';
        const selY = currentDate.slice(0, 4), selM = currentDate.slice(4, 6), selD = currentDate.slice(6, 8);
        const selDate = new Date(selY, selM - 1, selD);
        const isWeekend = selDate.getDay() === 0 || selDate.getDay() === 6;
        const selLabel = selM + '/' + selD;
        statusText.textContent = isWeekend
            ? selLabel + ' 周末休市（无复盘数据）'
            : selLabel + ' 该日暂无复盘数据';
        statusText.className = 'text-amber-400 text-xs';
    } else {
        statusDot.className = 'w-1.5 h-1.5 rounded-full bg-emerald-500';
        statusText.textContent = '已就绪';
        statusText.className = 'text-emerald-400 text-xs';
    }
}

// ── 1A. 驾驶舱：六大指数 + 宽度闸门 + 风格 ──────────────
function renderCockpit(traffic, indices, style) {
    // V3.15: 宽度闸门徽章（OPEN/CLOSED，历史日期无数据显灰色）
    const gate = traffic.breadth_gate || null;
    let gateBadge, gateLabel;
    if (gate === 'OPEN') {
        gateBadge = 'bg-green-500/20 text-green-400 border-green-500/30';
        gateLabel = '闸门 OPEN';
    } else if (gate === 'CLOSED') {
        gateBadge = 'bg-red-500/20 text-red-400 border-red-500/30';
        gateLabel = '闸门 CLOSED';
    } else {
        gateBadge = 'bg-slate-600/40 text-slate-400 border-slate-600/30';
        gateLabel = '—';
    }

    // ── 上排：六大指数迷你卡 ──
    const displayIndices = [
        { ts_code: '__CSI__',     name: '中证全指' },
        { ts_code: '000001.SH',  name: '上证' },
        { ts_code: '399006.SZ',  name: '创业' },
        { ts_code: '000688.SH',  name: '科创' },
        { ts_code: '931643.CSI', name: '双创50' },
        { ts_code: '399303.SZ',  name: '国证2000' },
    ];

    document.getElementById('cockpitIndices').innerHTML = displayIndices.map(d => {
        let close = null, pct_chg = null;
        if (d.ts_code === '__CSI__') {
            close = traffic.index_close;
            pct_chg = traffic.index_pct_chg;
        } else {
            const idx = indices.find(i => i.ts_code === d.ts_code);
            if (idx) {
                close = idx.close;
                pct_chg = idx.pct_chg;
            }
        }
        const pctNum = Number(pct_chg);
        const hasPct = pct_chg != null && Number.isFinite(pctNum);
        const colorClass = hasPct ? (pctNum >= 0 ? 'text-red-400' : 'text-green-400') : 'text-slate-500';
        const sign = hasPct && pctNum >= 0 ? '+' : '';
        return `<div class="bg-slate-800/50 rounded-lg px-1.5 py-1 sm:px-2 sm:py-1.5 text-center border border-slate-700/50">
            <div class="text-[9px] sm:text-[10px] text-slate-500 truncate">${escapeHtml(d.name)}</div>
            <div class="text-[11px] sm:text-xs font-mono font-bold truncate">${fmtNum(close, 2)}</div>
            <div class="text-[9px] sm:text-[10px] font-mono ${colorClass}">${hasPct ? sign + pctNum.toFixed(2) + '%' : '—'}</div>
        </div>`;
    }).join('');

    // ── 下排：状态栏（突出结论）──
    // 风格语义转换：将 style_direction + style_stable 合并为人话
    const styleLabelMap = {
        '中大市值_稳定': { label: '大票主导', cls: 'bg-blue-500/25 text-blue-300' },
        '中大市值_波动': { label: '大票偏强', cls: 'bg-blue-500/15 text-blue-400/70' },
        '中小盘_稳定':   { label: '小票主导', cls: 'bg-orange-500/25 text-orange-300' },
        '中小盘_波动':   { label: '小票偏强', cls: 'bg-orange-500/15 text-orange-400/70' },
        '均衡_稳定':     { label: '同步',     cls: 'bg-slate-600/40 text-slate-300' },
        '均衡_波动':     { label: '混沌',     cls: 'bg-slate-600/40 text-slate-500 italic' },
        '撕裂_波动':     { label: '撕裂',     cls: 'bg-red-500/25 text-red-300' },
        '撕裂_稳定':     { label: '撕裂',     cls: 'bg-red-500/25 text-red-300' },
    };
    const styleKey = `${style.style_direction || '—'}_${style.style_stable ? '稳定' : '波动'}`;
    const styleInfo = styleLabelMap[styleKey] || { label: '—', cls: 'bg-slate-600 text-slate-400' };

    // 闸门数值段
    const c250 = traffic.count_250y, c250ma = traffic.count_250y_ma10;
    const w50 = traffic.width_50, w50ma = traffic.width_50_ma10;
    const c250Txt = c250 != null ? `${fmtNum(c250, 0)}/${fmtNum(c250ma, 1)}` : '—';
    const w50Txt = w50 != null ? `${fmtNum(w50, 1)}%/${w50ma != null ? fmtNum(w50ma, 1) + '%' : '—'}` : '—';

    document.getElementById('cockpitStatus').innerHTML = `
        <span class="inline-flex items-center gap-1 px-2 py-1 rounded-full text-xs font-bold border ${gateBadge}">
            ${gateLabel}
        </span>
        <span class="text-slate-600 text-xs">·</span>
        <span class="text-xs text-slate-300">新高 ${c250Txt}</span>
        <span class="text-slate-600 text-xs">·</span>
        <span class="text-xs text-slate-300">50日线 ${w50Txt}</span>
        <span class="text-slate-600 text-xs">·</span>
        <span class="px-2 py-0.5 rounded-full text-xs font-semibold ${styleInfo.cls}">${styleInfo.label}</span>`;

    // 熊市情绪冰点观察提示（仅 CLOSED 期按需展示）
    const alertBanner = document.getElementById('freezingAlertBanner');
    const fa = traffic.freezing_alert;
    if (alertBanner) {
        if (fa && fa.active) {
            const styleByLevel = {
                deep_freeze: 'bg-cyan-500/10 border-cyan-500/40 text-cyan-200',
                rebound_watch: 'bg-amber-500/10 border-amber-500/40 text-amber-200',
                cold: 'bg-slate-700/40 border-slate-600/60 text-slate-300',
            };
            alertBanner.className = `mt-2 px-3 py-2 rounded-lg border text-xs leading-relaxed ${styleByLevel[fa.level] || styleByLevel.cold}`;
            alertBanner.innerHTML = `<span class="font-bold mr-1.5">[${escapeHtml(fa.label)}]</span>${escapeHtml(fa.hint)}`;
            alertBanner.classList.remove('hidden');
        } else {
            alertBanner.classList.add('hidden');
            alertBanner.innerHTML = '';
        }
    }
}


// ── 1C. AI 市场总结 ─────────────────────────────────────
function renderMarketSummary(text) {
    document.getElementById('marketSummary').textContent = text || 'AI 总结暂未生成';
}

function toggleL3Matrix() {
    const box = document.getElementById('top100HeatmapsWrap');
    const btn = document.getElementById('toggleL3MatrixBtn');
    if (!box || !btn) return;
    box.classList.toggle('hidden');
    btn.textContent = box.classList.contains('hidden') ? '热力图 ▸' : '热力图 ▾';
}

function _renderHeatmapTable(dates, rows, colLabel) {
    if (!rows || rows.length === 0) {
        return '<span class="text-slate-500">暂无数据</span>';
    }
    const fmtDay = d => `${d.slice(4, 6)}/${d.slice(6, 8)}`;
    const headCols = dates.map(d => `<th class="text-center px-1.5 py-1.5 font-mono text-slate-400 font-medium">${fmtDay(d)}</th>`).join('');
    const rowsHtml = rows.map(ind => {
        const cells = (ind.counts || []).map(cnt => {
            let cls = 'text-slate-600';
            if (cnt >= 10) cls = 'bg-red-500/25 text-red-200 font-semibold';
            else if (cnt >= 6) cls = 'bg-amber-500/20 text-amber-200 font-medium';
            else if (cnt >= 3) cls = 'bg-sky-500/15 text-sky-300';
            else if (cnt > 0) cls = 'text-slate-300';
            return `<td class="text-center px-1.5 py-1 font-mono rounded ${cls}">${cnt || '-'}</td>`;
        }).join('');
        const deltaStr = ind.delta > 0
            ? `<span class="text-up">+${ind.delta}</span>`
            : (ind.delta < 0 ? `<span class="text-down">${ind.delta}</span>` : '<span class="text-slate-500">0</span>');
        return `<tr class="border-t border-slate-700/40">
            <td class="px-1.5 py-1 text-slate-200 whitespace-nowrap">${escapeHtml(ind.name)}</td>
            ${cells}
            <td class="text-right px-1.5 py-1 font-mono">${deltaStr}</td>
        </tr>`;
    }).join('');
    return `
        <table class="w-full text-xs">
            <thead>
                <tr class="text-slate-500">
                    <th class="text-left px-1.5 py-1.5 font-medium">${colLabel}</th>
                    ${headCols}
                    <th class="text-right px-1.5 py-1.5 font-medium">较前日</th>
                </tr>
            </thead>
            <tbody>${rowsHtml}</tbody>
        </table>`;
}

function renderTop100Continuity(cont, rawThemeClusters) {
    const badgesEl = document.getElementById('top100OverlapBadges');
    const summaryEl = document.getElementById('crossDaySummaryText');
    const conceptEl = document.getElementById('top100ConceptMatrix');
    const matrixEl = document.getElementById('top100MatrixContainer');
    const coreEl = document.getElementById('top100CoreStocks');
    if (!matrixEl) return;

    // 提取 AI 跨日资金迁徙大白话解读（来自 theme_clusters.cross_day_summary）
    let crossSummary = '';
    if (rawThemeClusters) {
        try {
            const parsed = typeof rawThemeClusters === 'string' ? JSON.parse(rawThemeClusters) : rawThemeClusters;
            crossSummary = (parsed && parsed.cross_day_summary) ? String(parsed.cross_day_summary).trim() : '';
        } catch (e) {
            crossSummary = '';
        }
    }
    if (summaryEl) {
        if (crossSummary) {
            summaryEl.textContent = crossSummary;
            summaryEl.className = 'text-sm text-slate-200 leading-relaxed';
        } else {
            summaryEl.textContent = '历史日期尚未生成 AI 跨日主线解读（新跑管线或修复该日主线雷达后自动显示）。';
            summaryEl.className = 'text-xs text-slate-500 leading-relaxed';
        }
    }

    if (!cont || !cont.dates || cont.dates.length === 0) {
        if (badgesEl) badgesEl.innerHTML = '';
        if (conceptEl) conceptEl.innerHTML = '<span class="text-slate-500">暂无近 5 日 TOP100 数据</span>';
        matrixEl.innerHTML = '<span class="text-slate-500">暂无近 5 日 TOP100 数据</span>';
        if (coreEl) coreEl.innerHTML = '';
        return;
    }

    if (badgesEl) {
        const lastOv = cont.overlaps && cont.overlaps.length > 0 ? cont.overlaps[cont.overlaps.length - 1] : null;
        if (lastOv && lastOv.overlap !== null && lastOv.overlap !== undefined) {
            const ovCls = lastOv.overlap >= 70
                ? 'bg-red-500/15 text-red-300 border-red-500/30'
                : (lastOv.overlap >= 55 ? 'bg-amber-500/15 text-amber-300 border-amber-500/30' : 'bg-slate-700/60 text-slate-300 border-slate-600/40');
            const ovLabel = lastOv.overlap >= 70 ? '资金聚焦' : (lastOv.overlap >= 55 ? '温和轮动' : '大风车洗牌');
            badgesEl.innerHTML = `<span class="px-2 py-0.5 rounded-full border ${ovCls}">日重合 ${lastOv.overlap}/${lastOv.total} · ${ovLabel}</span>`;
        } else {
            badgesEl.innerHTML = '';
        }
    }

    if (conceptEl) {
        conceptEl.innerHTML = _renderHeatmapTable(cont.dates, cont.concepts, '概念板块');
    }
    matrixEl.innerHTML = _renderHeatmapTable(cont.dates, cont.industries, 'L3 细分行业');

    if (coreEl) {
        const core = cont.persistent_core || [];
        if (core.length > 0) {
            const tags = core.map(s => {
                const pct = Number(s.pct_chg || 0);
                const pCls = pct >= 0 ? 'text-up' : 'text-down';
                return `<span class="inline-block mr-2 mb-1 px-1.5 py-0.5 rounded bg-slate-800/80 border border-slate-700/60 text-slate-300">${escapeHtml(s.name)} <span class="text-slate-500">${escapeHtml(s.ind)}</span> <span class="font-mono ${pCls}">${pct >= 0 ? '+' : ''}${pct.toFixed(1)}%</span></span>`;
            }).join('');
            coreEl.innerHTML = `<span class="text-slate-500 mr-1.5">近5日常驻核心:</span>${tags}`;
        } else {
            coreEl.innerHTML = '';
        }
    }
}

function renderSignalFeedback(fb, traffic) {
    const winEl = document.getElementById('signalFeedbackWindow');
    const bodyEl = document.getElementById('signalFeedbackBody');
    const verdictEl = document.getElementById('signalFeedbackVerdict');
    if (!bodyEl) return;

    if (!fb || !fb.strategies || Object.keys(fb.strategies).length === 0) {
        if (winEl) winEl.textContent = '--';
        bodyEl.innerHTML = '<div class="text-slate-500">近 15 个交易日暂无已结算的历史信号样本</div>';
        if (verdictEl) verdictEl.classList.add('hidden');
        return;
    }

    const fmtD = d => d ? `${d.slice(4, 6)}/${d.slice(6, 8)}` : '--';
    if (winEl) {
        winEl.textContent = `${fmtD(fb.start_date)} ~ ${fmtD(fb.end_date)} (${fb.window_days}日)`;
    }

    const labelMap = {
        MomentumCoarseFilter: '五关突破信号池',
        ma10_golden_pit: 'MA10 黄金坑',
    };

    const fmtStat = (title, st) => {
        if (!st || !st.count) {
            return `<div class="bg-slate-800/40 rounded-lg p-2 border border-slate-700/40 opacity-60">
                <div class="text-[11px] text-slate-500">${title}</div>
                <div class="text-slate-500 mt-0.5">暂无样本 (N=0)</div>
            </div>`;
        }
        const muted = st.low_sample ? 'opacity-65 border-slate-700/40' : 'border-slate-700/70';
        const retCls = st.avg_ret >= 0 ? 'text-up' : 'text-down';
        const exCls = (st.avg_excess || 0) >= 0 ? 'text-up' : 'text-down';
        const warn = st.low_sample ? '<span class="ml-1 px-1 py-0.2 rounded bg-slate-700 text-slate-300 text-[10px]">样本不足</span>' : '';
        return `<div class="bg-slate-800/60 rounded-lg p-2 border ${muted}">
            <div class="flex items-center justify-between text-[11px] text-slate-400">
                <span>${title}${warn}</span>
                <span class="font-mono text-slate-500">N=${st.count}</span>
            </div>
            <div class="mt-1 flex items-baseline gap-2.5 font-mono">
                <span class="text-sm font-bold text-slate-200">胜率 ${st.win_rate}%</span>
                <span class="${retCls}">均收 ${st.avg_ret >= 0 ? '+' : ''}${st.avg_ret}%</span>
                ${st.avg_excess !== null ? `<span class="${exCls} text-[11px]">超额 ${st.avg_excess >= 0 ? '+' : ''}${st.avg_excess}%</span>` : ''}
            </div>
        </div>`;
    };

    const keys = ['MomentumCoarseFilter', 'ma10_golden_pit'].filter(k => fb.strategies[k]);
    Object.keys(fb.strategies).forEach(k => { if (!keys.includes(k)) keys.push(k); });

    bodyEl.innerHTML = keys.map(k => {
        const s = fb.strategies[k];
        return `<div class="space-y-1.5">
            <div class="text-xs font-semibold text-slate-300">${escapeHtml(labelMap[k] || k)}</div>
            <div class="grid grid-cols-1 sm:grid-cols-3 gap-2">
                ${fmtStat('T+1 隔日溢价', s.t1)}
                ${fmtStat('T+3 收盘溢价', s.t3)}
                ${fmtStat('T+1开→T+3收', s.t1o_t3c)}
            </div>
        </div>`;
    }).join('');

    // 确定性白话解读与操作指导（以五关突破主策略为准，严格对齐 breadth_gate）
    if (verdictEl) {
        const mainStrat = fb.strategies.MomentumCoarseFilter || fb.strategies[keys[0]];
        const t1 = mainStrat?.t1;
        const t3 = mainStrat?.t3;
        const exec3 = mainStrat?.t1o_t3c;
        const gateClosed = traffic && traffic.breadth_gate === 'CLOSED';
        const gateSuffix = gateClosed ? '（当前宽度闸门 CLOSED，仍强制禁止开新仓）' : '';

        let cls = 'bg-slate-800/60 border-slate-700/60 text-slate-300';
        let text = '';
        if (!t1 || t1.count < 5) {
            text = `⚪ 样本稀疏（近15日仅 ${t1?.count || 0} 只已结算信号）：统计参考度偏低，说明市场缺乏趋势突破标的，保持耐心观望。${gateSuffix}`;
        } else if (t1.win_rate < 45 || t1.avg_ret < 0) {
            cls = 'bg-red-500/10 border-red-500/30 text-red-200';
            text = `🔴 突破负反馈：近15日突破隔日溢价胜率仅 ${t1.win_rate}%（均收 ${t1.avg_ret >= 0 ? '+' : ''}${t1.avg_ret}%），当前环境严重不适配追突破，严禁追高。${gateSuffix}`;
        } else if (
            t1.win_rate >= 55 &&
            t3 && t3.count >= 5 && t3.avg_ret >= 2.0 && t3.avg_ret >= t1.avg_ret &&
            (!exec3 || exec3.count < 5 || exec3.avg_ret > 0)
        ) {
            cls = 'bg-emerald-500/10 border-emerald-500/30 text-emerald-200';
            const execNote = (exec3 && exec3.count >= 5)
                ? `，次日开盘买→T+3 实盘均收 ${exec3.avg_ret >= 0 ? '+' : ''}${exec3.avg_ret}%`
                : '';
            text = `🟢 突破顺风（接力强）：隔日溢价胜率 ${t1.win_rate}% 且 3 日均收扩大至 +${t3.avg_ret}%${execNote}，市场认可突破接力，可按纪律执行买点。${gateSuffix}`;
        } else {
            cls = 'bg-amber-500/10 border-amber-500/30 text-amber-200';
            let t3Note = '持续接力偏弱';
            if (exec3 && exec3.count >= 5 && exec3.avg_ret < 0) {
                t3Note = `但次日开盘追买→T+3 实盘均收 ${exec3.avg_ret}%（谨防高开低走陷阱）`;
            } else if (t3 && t3.count >= 5) {
                t3Note = `但 3 日收盘胜率 ${t3.win_rate}% / 均收 ${t3.avg_ret >= 0 ? '+' : ''}${t3.avg_ret}%，冲高后易回吐`;
            }
            text = `🟡 接力一般（防一日游）：隔日溢价虽有小幅正反馈（胜率 ${t1.win_rate}%，均收 +${t1.avg_ret}%），${t3Note}，不宜盲目追高或重仓格局。${gateSuffix}`;
        }
        verdictEl.className = `text-xs leading-relaxed px-3 py-2 rounded-lg border ${cls}`;
        verdictEl.textContent = text;
        verdictEl.classList.remove('hidden');
    }
}

// ── 2. 中腰部战情室：主线雷达卡片流 ───────────────────
// ── 2b. 信号池 AI 总结（三段式：总览 / 强势概念 / 选股启示） ──
function renderSignalPoolSummary(summary) {
    const overviewEl = document.getElementById('signalPoolOverview');
    const strongEl = document.getElementById('signalPoolStrong');
    const adviceEl = document.getElementById('signalPoolAdvice');

    if (!summary) {
        if (overviewEl) overviewEl.textContent = '信号池 AI 总结暂未生成';
        if (strongEl) strongEl.style.display = 'none';
        if (adviceEl) adviceEl.style.display = 'none';
        return;
    }

    // 后端 summary 用 \n\n 分隔三段
    const parts = String(summary).split('\n\n').map(s => s.trim()).filter(Boolean);

    if (overviewEl) {
        overviewEl.textContent = parts[0] || summary;
    }

    if (strongEl) {
        if (parts[1]) {
            strongEl.style.display = 'block';
            strongEl.querySelector('p').textContent = parts[1].replace(/^强势概念[：:]/, '');
        } else {
            strongEl.style.display = 'none';
        }
    }

    if (adviceEl) {
        if (parts[2]) {
            adviceEl.style.display = 'block';
            adviceEl.querySelector('p').textContent = parts[2].replace(/^选股启示[：:]/, '');
        } else {
            adviceEl.style.display = 'none';
        }
    }
}

// ── 2. 中腰部战情室：主线雷达卡片流 ───────────────────
function renderWarRoom(clusters) {
    const cardsContainer = document.getElementById('clusterCards');
    const aiFailDiv = document.getElementById('clusterAiFail');

    cardsContainer.innerHTML = '';
    aiFailDiv.classList.add('hidden');

    // Normalize: 兼容 plain array 和 {clusters: [...]} 两种格式
    if (Array.isArray(clusters)) clusters = { clusters };
    if (!clusters || !clusters.clusters || clusters.clusters.length === 0) {
        aiFailDiv.classList.remove('hidden');
        return;
    }

    renderClusterCards(clusters.clusters, cardsContainer);
}

function renderClusterCards(clusters, container) {
    const borderMap = {
        '今日绝对主线': 'cluster-mainline',
        '新主线发车': 'cluster-emerging',
        '防守阵地': 'cluster-defense',
        '轮动/诱多噪音': 'cluster-noise',
    };
    const typeTagMap = {
        '今日绝对主线': 'tag-mainline',
        '新主线发车': 'tag-emerging',
        '防守阵地': 'tag-defense',
        '轮动/诱多噪音': 'tag-noise',
    };
    const tagLabelMap = {
        '[常驻中军]': 'bg-sky-500/15 text-sky-400 text-[10px] px-1.5 py-0.5 rounded',
        '[插班生]': 'bg-violet-500/15 text-violet-400 text-[10px] px-1.5 py-0.5 rounded',
        '[新晋]': 'bg-emerald-500/15 text-emerald-400 text-[10px] px-1.5 py-0.5 rounded',
        '[坚实大阳]': 'bg-red-500/15 text-red-400 text-[10px] px-1.5 py-0.5 rounded',
        '[右侧新高附近]': 'bg-amber-500/15 text-amber-400 text-[10px] px-1.5 py-0.5 rounded',
        '[长上影诱多]': 'bg-pink-500/15 text-pink-400 text-[10px] px-1.5 py-0.5 rounded',
        '[左侧超跌脉冲]': 'bg-slate-500/15 text-slate-400 text-[10px] px-1.5 py-0.5 rounded',
    };

    container.innerHTML = clusters.map(c => {
        const borderCls = borderMap[c.cluster_type] || 'cluster-noise';
        const typeCls = typeTagMap[c.cluster_type] || 'tag-noise';

        // 左列：股票名 + 涨跌幅（固定不动）
        const leftCols = c.stocks.map(s => {
            let pct = s.pct_chg, cls = s.close;
            if (pct == null || cls == null) {
                const sig = (allData?.signals || []).find(x => x.ts_code === s.code || x.ts_code?.replace(/\..*/, '') === s.code);
                if (sig) { pct = sig.pct_chg; cls = sig.close; }
            }
            let chgHtml = '';
            if (pct != null && cls != null && Number.isFinite(Number(pct)) && Number.isFinite(Number(cls))) {
                const pctN = Number(pct), clsN = Number(cls);
                const denom = 1 + pctN / 100;
                const amt = Math.abs(denom) > 1e-6 ? (clsN - clsN / denom) : 0;
                const clr = pctN >= 0 ? 'text-up' : 'text-down';
                const sgn = pctN >= 0 ? '+' : '';
                chgHtml = `<span class="font-mono text-[11px] ${clr}">${sgn}${amt.toFixed(2)} ${sgn}${pctN.toFixed(2)}%</span>`;
            }
            return `<div class="flex items-center gap-1.5 text-xs whitespace-nowrap" style="height:1.8em">
                <span class="text-slate-300 w-12 shrink-0">${escapeHtml(s.name)}</span>
                ${chgHtml}
            </div>`;
        }).join('');

        // 右列：所有标签统一滑动（一个卡片一个滑动区，空白也能滑）
        const rightCols = c.stocks.map(s => {
            const tagsHtml = (s.tags || []).map(t =>
                `<span class="${tagLabelMap[t] || 'bg-slate-700 text-slate-400 text-[10px] px-1.5 py-0.5 rounded'}">${escapeHtml(t)}</span>`
            ).join(' ');
            return `<div class="flex items-center gap-1 text-xs whitespace-nowrap" style="height:1.8em">${tagsHtml}</div>`;
        }).join('');

        return `<div class="glass-card rounded-lg p-3 ${borderCls}">
            <div class="flex items-center gap-2 mb-1.5">
                <span class="text-xs font-bold px-2 py-0.5 rounded ${typeCls}">${escapeHtml(c.cluster_type)}</span>
                <span class="text-sm font-semibold text-slate-200 flex-1">${escapeHtml(c.cluster_name)}</span>
                <span class="cluster-toggle" onclick="toggleClusterStocks(this)" title="折叠/展开">▾</span>
            </div>
            <p class="text-xs text-slate-400 mb-2 leading-relaxed">${escapeHtml(c.core_logic)}</p>
            <div class="cluster-stocks mt-2 pt-2 border-t border-slate-700/40">
                <div class="flex">
                    <div class="shrink-0 space-y-1">${leftCols}</div>
                    <div class="overflow-x-auto space-y-1 max-w-[9em] ml-auto cluster-tags-scroll" style="scrollbar-width:none;-webkit-overflow-scrolling:touch">
                        ${rightCols}
                    </div>
                </div>
            </div>
        </div>`;
    }).join('');
}

function toggleClusterStocks(el) {
    const card = el.closest('.glass-card');
    const stocks = card.querySelector('.cluster-stocks');
    if (!stocks) return;
    stocks.classList.toggle('collapsed');
    el.textContent = stocks.classList.contains('collapsed') ? '▸' : '▾';
}

function toggleSection(name) {
    const bodies = document.querySelectorAll('.signals-body');
    const toggle = event.currentTarget;
    const isCollapsed = bodies.length > 0 && bodies[0].classList.contains('collapsed');
    bodies.forEach(b => b.classList.toggle('collapsed'));
    toggle.textContent = isCollapsed ? '▾' : '▸';
}

// ── 3. 底部信号池：筛选 + 表格 + 展开（AI总评+Agent D）──
let signalFilterState = {};
let signalSortField = 'amount';
let _allSignals = []; // 保存原始信号数据供排序用

function toggleSignalSort(field) {
    signalSortField = field;
    // 更新箭头指示
    applySignalFilter(_allSignals);
}

function renderSignalPool(signals) {
    const tbody = document.getElementById('signalTableBody');
    const emptyDiv = document.getElementById('signalEmpty');
    const countEl = document.getElementById('signalCount');

    const ma10Tbody = document.getElementById('ma10SignalTableBody');
    const ma10EmptyDiv = document.getElementById('ma10SignalEmpty');
    const ma10CountEl = document.getElementById('ma10SignalCount');

    if (!signals || signals.length === 0) {
        tbody.innerHTML = '';
        emptyDiv.classList.remove('hidden');
        countEl.textContent = '(0 条)';
        ma10Tbody.innerHTML = '';
        ma10EmptyDiv.classList.remove('hidden');
        ma10CountEl.textContent = '(0 条)';
        return;
    }
    emptyDiv.classList.add('hidden');
    _allSignals = signals;

    // 按 strategy 拆分两个池
    const breakoutSignals = signals.filter(s => s.strategy !== 'ma10_golden_pit');
    const ma10Signals = signals.filter(s => s.strategy === 'ma10_golden_pit');

    applySignalFilter(breakoutSignals);
    renderMa10SignalPool(ma10Signals);
}

function buildThemeMatchBadge(tm) {
    if (!tm || !tm.cluster_name) return '';
    const daysTag = tm.days_hit > 1 ? `×${tm.days_hit}d` : '';
    const label = escapeHtml(tm.cluster_name);
    if (tm.is_main_theme) {
        return `<span class="text-[10px] bg-violet-500/25 text-violet-200 border border-violet-500/40 px-1.5 py-0.5 rounded ml-1" title="${escapeHtml(tm.cluster_type || '主线')}">主线·${label}${daysTag}</span>`;
    }
    return `<span class="text-[10px] bg-slate-700/70 text-slate-300 border border-slate-600/60 px-1.5 py-0.5 rounded ml-1" title="${escapeHtml(tm.cluster_type || '主线雷达')}">雷达·${label}${daysTag}</span>`;
}

function applySignalFilter(signals) {
    const tbody = document.getElementById('signalTableBody');
    const countEl = document.getElementById('signalCount');
    const themeOnlyEl = document.getElementById('themeOnlyToggle');
    const themeHitCountEl = document.getElementById('themeHitCount');

    const hitCount = signals.filter(s => !!s.theme_match).length;
    if (themeHitCountEl) {
        themeHitCountEl.textContent = hitCount > 0 ? `(${hitCount}/${signals.length})` : '(0)';
    }

    let filtered = signals;
    if (themeOnlyEl && themeOnlyEl.checked) {
        filtered = filtered.filter(s => !!s.theme_match);
    }

    // 排序：真主线命中 > 雷达命中 > 成交额降序
    filtered = [...filtered].sort((a, b) => {
        const am = a.theme_match?.is_main_theme ? 2 : (a.theme_match ? 1 : 0);
        const bm = b.theme_match?.is_main_theme ? 2 : (b.theme_match ? 1 : 0);
        if (bm !== am) return bm - am;
        return (b.amount || 0) - (a.amount || 0);
    });

    countEl.textContent = `(${filtered.length} 条)`;

    if (filtered.length === 0) {
        tbody.innerHTML = '<tr><td colspan="5" class="text-center text-slate-500 py-8 text-xs">无匹配信号</td></tr>';
        return;
    }

    tbody.innerHTML = filtered.map((s, i) => {
        const pctCls = s.pct_chg >= 0 ? 'text-up' : 'text-down';
        const pctSign = s.pct_chg >= 0 ? '+' : '';

        let matchedEssays = [];
        try { matchedEssays = s.matched_essays ? JSON.parse(s.matched_essays) : []; } catch(e) {}

        const badges = [];
        if (s.is_limit_up) badges.push('<span class="text-[10px] bg-red-500/20 text-red-400 px-1 rounded">涨停</span>');
        if (s.is_big_yang && !s.is_limit_up) badges.push('<span class="text-[10px] bg-orange-500/20 text-orange-400 px-1 rounded">大阳</span>');
        if (s.theme_match) badges.push(buildThemeMatchBadge(s.theme_match));

        const rowId = `row-${i}`;
        const pctNum = Number(s.pct_chg);
        const hasPct = s.pct_chg != null && Number.isFinite(pctNum);
        const pctText = hasPct ? `${pctSign}${pctNum.toFixed(2)}%` : '—';

        return `<tr class="signal-row border-b border-slate-700/30" id="${rowId}" onclick="_klineSource='signals'; openKlineModal('${escapeHtml(s.ts_code)}', null, '${escapeHtml(s.date)}')">
            <td class="px-2 sm:px-3 py-3 font-mono text-slate-400 text-[10px] sm:text-xs">${escapeHtml((s.ts_code || '').replace('.SZ','').replace('.SH',''))}</td>
            <td class="px-2 sm:px-3 py-3 font-medium text-slate-200 whitespace-nowrap">${escapeHtml(s.name)} ${badges.join('')}</td>
            <td class="px-2 sm:px-3 py-3 text-right font-mono ${pctCls}">${pctText}</td>
            <td class="px-2 sm:px-3 py-3 text-slate-400 text-[10px] sm:text-xs whitespace-nowrap">${escapeHtml(s.industry || '—')}</td>
            <td class="px-2 sm:px-3 py-3 text-violet-300 text-[10px] sm:text-xs whitespace-nowrap">${escapeHtml(s.ai_concepts || '—')}</td>
        </tr>`;
    }).join('');
}

// ── MA10 黄金坑候选池渲染（与五关池统一主线置顶 + 联动主线过滤）──
function renderMa10SignalPool(signals) {
    const tbody = document.getElementById('ma10SignalTableBody');
    const emptyDiv = document.getElementById('ma10SignalEmpty');
    const countEl = document.getElementById('ma10SignalCount');
    const themeOnlyEl = document.getElementById('themeOnlyToggle');

    if (!signals || signals.length === 0) {
        tbody.innerHTML = '';
        emptyDiv.classList.remove('hidden');
        countEl.textContent = '(0 条)';
        return;
    }

    let filtered = signals;
    if (themeOnlyEl && themeOnlyEl.checked) {
        filtered = filtered.filter(s => !!s.theme_match);
    }
    if (filtered.length === 0) {
        tbody.innerHTML = '<tr><td colspan="6" class="text-center text-slate-500 py-8 text-xs">无匹配信号</td></tr>';
        emptyDiv.classList.add('hidden');
        countEl.textContent = '(0 条)';
        return;
    }
    emptyDiv.classList.add('hidden');

    // 真主线置顶 > 雷达置顶 > 旗杆涨幅降序
    const sorted = [...filtered].sort((a, b) => {
        const am = a.theme_match?.is_main_theme ? 2 : (a.theme_match ? 1 : 0);
        const bm = b.theme_match?.is_main_theme ? 2 : (b.theme_match ? 1 : 0);
        if (bm !== am) return bm - am;
        return (Number(b.flagpole_gain) || 0) - (Number(a.flagpole_gain) || 0);
    });

    countEl.textContent = `(${sorted.length} 条)`;

    tbody.innerHTML = sorted.map((s, i) => {
        const pctNum = Number(s.pct_chg);
        const hasPct = s.pct_chg != null && Number.isFinite(pctNum);
        const pctCls = hasPct && pctNum >= 0 ? 'text-up' : 'text-down';
        const pctSign = hasPct && pctNum >= 0 ? '+' : '';
        const ma10Ratio = fmtNum(s.ma10_ratio, 3);
        const flagpoleGain = s.flagpole_gain != null && Number.isFinite(Number(s.flagpole_gain)) ? Number(s.flagpole_gain).toFixed(1) + '%' : '—';
        const volRatio = fmtNum(s.vol_ratio_to_ma5, 2);

        const rowId = `ma10-row-${i}`;

        return `<tr class="signal-row border-b border-slate-700/30" id="${rowId}" onclick="_klineSource='ma10'; openKlineModal('${escapeHtml(s.ts_code)}', null, '${escapeHtml(s.date)}')">
            <td class="px-2 sm:px-3 py-3 font-mono text-slate-400 text-[10px] sm:text-xs">${escapeHtml((s.ts_code || '').replace('.SZ','').replace('.SH',''))}</td>
            <td class="px-2 sm:px-3 py-3 font-medium text-slate-200 whitespace-nowrap">${escapeHtml(s.name)} <span class="text-[10px] bg-emerald-500/20 text-emerald-400 px-1 rounded">MA10</span>${buildThemeMatchBadge(s.theme_match)}</td>
            <td class="px-2 sm:px-3 py-3 text-right font-mono ${pctCls}">${hasPct ? pctSign + pctNum.toFixed(2) + '%' : '—'}</td>
            <td class="px-2 sm:px-3 py-3 text-right font-mono text-emerald-300 text-[10px] sm:text-xs">${ma10Ratio}</td>
            <td class="px-2 sm:px-3 py-3 text-right font-mono text-amber-300 text-[10px] sm:text-xs">${flagpoleGain}</td>
            <td class="px-2 sm:px-3 py-3 text-right font-mono text-slate-400 text-[10px] sm:text-xs">${volRatio}</td>
        </tr>`;
    }).join('');
}

function toggleSignalDetail(detailId, rowId) {
    const detail = document.getElementById(detailId);
    const row = document.getElementById(rowId);
    if (!detail || !row) return;
    const isOpen = detail.classList.contains('open');
    document.querySelectorAll('.expand-detail.open').forEach(d => d.classList.remove('open'));
    document.querySelectorAll('.signal-row.expanded').forEach(r => r.classList.remove('expanded'));
    if (!isOpen) {
        detail.classList.add('open');
        row.classList.add('expanded');
    }
}


// ── Modal 打分明细（V3.13 已删除三维打分，保留空函数避免旧调用报错）────
function renderModalScoring(signal) {
    // no-op: 三维打分与 AI 看图已移除
}

// ── 小作文渲染：AI 摘要 + 原文列表 ─────────────────────
function renderModalEssays(signal) {
    // 原文列表
    const listEl = document.getElementById('modalEssaysList');
    let essays = [];
    if (signal.matched_essays) {
        try { essays = typeof signal.matched_essays === 'string' ? JSON.parse(signal.matched_essays) : signal.matched_essays; } catch(e) {
            console.warn('[renderModalEssays] matched_essays parse failed:', e);
        }
    }

    // 按 signal 日期前推 7 天切分：近7日 vs 历史
    const signalDate = signal.date || signal.trade_date;
    let recentEssays = essays;
    let historicalEssays = [];
    if (signalDate) {
        // 兼容 YYYYMMDD 与 YYYY-MM-DD：Safari/部分浏览器无法解析 20260701
        const normSignalDate = String(signalDate).replace(/^(\d{4})(\d{2})(\d{2})$/, '$1-$2-$3');
        const cutoff = new Date(normSignalDate);
        cutoff.setDate(cutoff.getDate() - 7);
        cutoff.setHours(0, 0, 0, 0);
        if (!isNaN(cutoff.getTime())) {
            recentEssays = essays.filter(e => {
                if (!e.datetime) return false;
                const dt = new Date(e.datetime.replace(' ', 'T'));
                return !isNaN(dt.getTime()) && dt >= cutoff;
            });
            historicalEssays = essays.filter(e => {
                if (!e.datetime) return false;
                const dt = new Date(e.datetime.replace(' ', 'T'));
                return !isNaN(dt.getTime()) && dt < cutoff;
            });
        }
    }

    // 摘要标签：有近7日小作文时显示“近7日私域摘要”，否则显示“历史私域摘要（参考）”
    const headerEl = document.querySelector('#modalAgentD h3');
    if (headerEl) {
        if (recentEssays.length > 0) {
            headerEl.textContent = 'Agent D · 近7日私域摘要';
        } else if (historicalEssays.length > 0) {
            headerEl.textContent = 'Agent D · 历史私域摘要（参考）';
        } else {
            headerEl.textContent = 'Agent D · 私域摘要';
        }
    }
    document.getElementById('modalAgentDText').textContent = signal.private_sentiment || '暂无小作文';

    if (!essays || essays.length === 0) {
        listEl.innerHTML = signal.private_sentiment
            ? '<p class="text-xs text-slate-500 mt-2">小作文原文未加载或已过期</p>'
            : '';
        return;
    }

    // 按时间倒序排列，最新的显示在最上面
    essays.sort((a, b) => (b.datetime || '').localeCompare(a.datetime || ''));

    function renderEssaySection(title, items, isHistorical) {
        if (!items || items.length === 0) return '';
        const colorClass = isHistorical ? 'text-slate-500' : 'text-slate-500';
        const borderClass = isHistorical ? 'border-slate-600/10' : 'border-violet-500/15';
        const bgClass = isHistorical ? 'bg-slate-500/5' : 'glass-card';
        return `
            <h3 class="text-xs ${colorClass} font-semibold mb-2 uppercase tracking-wider">${title} (${items.length} 篇)</h3>
            ${items.map((e, i) => `
                <div class="${bgClass} ${borderClass} border rounded-lg p-3 mb-2">
                    <div class="text-[10px] text-slate-600 mb-1">${e.datetime || ''}</div>
                    <p class="text-sm text-slate-300 leading-relaxed whitespace-pre-wrap">${(e.content || '').replace(/</g, '&lt;').replace(/>/g, '&gt;')}</p>
                </div>
            `).join('')}
        `;
    }

    listEl.innerHTML = `
        ${renderEssaySection('📄 近7日小作文', recentEssays, false)}
        ${renderEssaySection('📄 历史关联小作文（参考）', historicalEssays, true)}
    `;
}

// ── 筛选器事件绑定 ────────────────────────────────────
function setupFilterEvents() {
    const themeOnlyEl = document.getElementById('themeOnlyToggle');
    if (themeOnlyEl) {
        themeOnlyEl.addEventListener('change', () => {
            const breakoutSignals = (_allSignals || []).filter(s => s.strategy !== 'ma10_golden_pit');
            const ma10Signals = (_allSignals || []).filter(s => s.strategy === 'ma10_golden_pit');
            applySignalFilter(breakoutSignals);
            renderMa10SignalPool(ma10Signals);
        });
    }
}

// ── 错误处理 ────────────────────────────────────────────
function showError(msg) {
    document.getElementById('statusText').textContent = msg;
    document.getElementById('statusText').className = 'text-red-400 text-xs';
    document.getElementById('statusDot').className = 'w-1.5 h-1.5 rounded-full bg-red-500';
}

// ── 日期选择器 ──────────────────────────────────────────
function formatDateLabel(isoDate) {
    // isoDate = "2026-06-10", 显示为 "06/10"
    if (!isoDate) return '--/--';
    const parts = isoDate.split('-');
    return parts[1] + '/' + parts[2];
}

function openDatePicker() {
    const picker = document.getElementById('datePicker');
    // showPicker() 优先（Chrome/Edge 移动端原生日期滚轮）
    if (picker.showPicker) {
        picker.showPicker();
    } else {
        // 降级：focus + click 触发原生选择器
        picker.focus();
        picker.click();
    }
}

// ── 日期按钮显式触发选择器（修复桌面端透明 input 点击无效）────
document.getElementById('dateBtn').addEventListener('click', function(e) {
    // 如果点击已经落在原生 input 上且能正常工作，不要重复干预
    if (e.target && e.target.id === 'datePicker') return;
    e.preventDefault();
    e.stopPropagation();
    openDatePicker();
});

function toIsoDate(yyyymmdd) {
    if (!yyyymmdd || yyyymmdd.length !== 8) return '';
    return `${yyyymmdd.slice(0, 4)}-${yyyymmdd.slice(4, 6)}-${yyyymmdd.slice(6, 8)}`;
}

function updateDateNavButtons() {
    const prevBtn = document.getElementById('prevDateBtn');
    const nextBtn = document.getElementById('nextDateBtn');
    if (!prevBtn || !nextBtn) return;
    const idx = availableDates.indexOf(currentDate);
    // availableDates 为降序：[最新, ..., 最旧]
    if (idx === -1) {
        // 手动选到了无数据日：找相邻的有效交易日
        const older = availableDates.find(d => d < currentDate);
        const newer = [...availableDates].reverse().find(d => d > currentDate);
        prevBtn.disabled = !older;
        nextBtn.disabled = !newer;
    } else {
        prevBtn.disabled = idx >= availableDates.length - 1;
        nextBtn.disabled = idx <= 0;
    }
}

async function selectDate(date) {
    if (!date || date.length !== 8) return;
    currentDate = date;
    _xueqiuLoaded = false;
    const isoDate = toIsoDate(date);
    const picker = document.getElementById('datePicker');
    picker.value = isoDate;
    document.getElementById('dateLabel').textContent = formatDateLabel(isoDate);
    document.getElementById('statusText').textContent = '加载中...';
    document.getElementById('statusText').className = 'text-slate-400 text-xs';
    document.getElementById('statusDot').className = 'w-1.5 h-1.5 rounded-full bg-slate-600 pulse-dot';
    updateDateNavButtons();

    const data = await loadData(date);
    if (data) {
        renderAll(data);
        if (_currentMainTab === '大V') loadXueqiuSummaries();
    }
}

// ── 上一/下一交易日快捷翻页 ─────────────────────────────
document.getElementById('prevDateBtn').addEventListener('click', function() {
    const idx = availableDates.indexOf(currentDate);
    const target = idx !== -1
        ? availableDates[idx + 1]
        : availableDates.find(d => d < currentDate);
    if (target) selectDate(target);
});

document.getElementById('nextDateBtn').addEventListener('click', function() {
    const idx = availableDates.indexOf(currentDate);
    const target = idx !== -1
        ? availableDates[idx - 1]
        : [...availableDates].reverse().find(d => d > currentDate);
    if (target) selectDate(target);
});

// ── 日期选择器事件 ──────────────────────────────────────
document.getElementById('datePicker').addEventListener('change', async function() {
    const date = this.value.replace(/-/g, '');
    if (!date) return;
    // 未来日期二次拦截（按本地时区避免 UTC+8 凌晨 00:00~07:59 误拦截当天）
    const today = getLocalTodayIso().replace(/-/g, '');
    if (date > today) {
        document.getElementById('statusText').textContent = '不可选择未来日期';
        document.getElementById('statusText').className = 'text-red-400 text-xs';
        document.getElementById('statusDot').className = 'w-1.5 h-1.5 rounded-full bg-red-500';
        return;
    }
    await selectDate(date);
});

// ── 初始化 ──────────────────────────────────────────────
async function init() {
    setupFilterEvents();

    const dates = await fetchAvailableDates();
    if (dates.length === 0) {
        showError('本地数据库暂无复盘数据，请先运行管线（或确认通过 python scripts/serve_local.py 打开）');
        return;
    }

    const picker = document.getElementById('datePicker');
    picker.disabled = false;
    picker.max = getLocalTodayIso();

    const urlDate = new URLSearchParams(window.location.search).get('date');
    const initialDate = (urlDate && /^\d{8}$/.test(urlDate)) ? urlDate : dates[0];

    await selectDate(initialDate);

    const hashMatch = window.location.hash.match(/^#kline=([^&]+)(?:&date=([^&]+))?$/);
    if (hashMatch) {
        const hashTsCode = decodeURIComponent(hashMatch[1]);
        const hashDate = hashMatch[2] ? decodeURIComponent(hashMatch[2]) : null;
        setTimeout(() => openKlineModal(hashTsCode, null, hashDate), 200);
    }
}

init();

// ── 浏览器前进/后退 → K线开/关 ──────────────────────────
window.addEventListener('hashchange', () => {
    const hashMatch = window.location.hash.match(/^#kline=([^&]+)(?:&date=([^&]+))?$/);
    if (hashMatch) {
        const tsCode = decodeURIComponent(hashMatch[1]);
        const hashDate = hashMatch[2] ? decodeURIComponent(hashMatch[2]) : null;
        // 如果正在打开同一只股票且同信号日（由 openKlineModal 自身设置的 hash），跳过
        if (_openingKlineTs === tsCode) return;
        // 从仪表盘进入 K 线（例如点前进按钮回到之前的 K 线页）
        if (document.getElementById('klineModal').classList.contains('hidden')) {
            openKlineModal(tsCode, null, hashDate);
        }
    } else {
        // hash 被清空 → 关闭 K 线，回到仪表盘
        if (!document.getElementById('klineModal').classList.contains('hidden')) {
            closeKlineModal();
        }
    }
});

// ── 窗口 resize → 图表自适应 ────────────────────────────
let _resizeTimer = null;
window.addEventListener('resize', () => {
    clearTimeout(_resizeTimer);
    _resizeTimer = setTimeout(() => {
        if (chartCount250yInstance) chartCount250yInstance.resize();
        if (chartWidth50Instance) chartWidth50Instance.resize();
        if (chartAmountInstance) chartAmountInstance.resize();
        // ECharts K-line 图表 resize
        if (modalCharts.tvChart) {
            modalCharts.tvChart.resize();
        }
    }, 150);
});

