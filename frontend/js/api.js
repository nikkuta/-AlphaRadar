// AlphaRadar V3.18 - API 与数据工具模块

// ── 状态 ──────────────────────────────────────────────────
let currentDate = '';
let allData = null;
let currentReportRaw = null;
let availableDates = [];  // 降序排列的已有数据交易日 YYYYMMDD

// ── 数据加载（通过本地 Web 服务 API） ──────────────────────
async function fetchAvailableDates() {
    try {
        const resp = await fetch('/api/dates', { cache: 'no-store' });
        if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
        const json = await resp.json();
        availableDates = Array.isArray(json.dates) ? json.dates : [];
        return availableDates;
    } catch (e) {
        console.error('[AlphaRadar] 获取交易日列表失败:', e);
        return [];
    }
}

async function loadData(date) {
    const data = await fetchReportData(date);
    if (data) {
        data._nearestDate = date;
        data._isExact = !!data._hasData;
        return data;
    }
    showError('无法加载数据，请确认已启动 python scripts/serve_local.py');
    return null;
}

function fmtNum(val, digits = 2, fallback = '—') {
    if (val == null || val === '') return fallback;
    const num = Number(val);
    return Number.isFinite(num) ? num.toFixed(digits) : fallback;
}

function getLocalTodayIso() {
    const now = new Date();
    const y = now.getFullYear();
    const m = String(now.getMonth() + 1).padStart(2, '0');
    const d = String(now.getDate()).padStart(2, '0');
    return `${y}-${m}-${d}`;
}


function parseJsonArray(val) {
    if (Array.isArray(val)) return val;
    if (!val) return [];
    try {
        const parsed = JSON.parse(val);
        return Array.isArray(parsed) ? parsed : [];
    } catch (e) {
        return [];
    }
}

function escapeHtml(text) {
    if (!text) return '';
    return String(text)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#039;');
}

async function fetchReportData(date) {
    try {
        const url = date ? `/api/report?date=${encodeURIComponent(date)}` : '/api/report';
        const resp = await fetch(url, { cache: 'no-store' });
        if (!resp.ok) {
            console.error('[AlphaRadar] 拉取报告失败:', resp.status);
            return null;
        }
        const data = await resp.json();
        currentReportRaw = data;

        const statusText = document.getElementById('statusText');
        const statusDot = document.getElementById('statusDot');
        if (data.has_data) {
            statusText.textContent = '本地实时';
            statusText.className = 'text-emerald-400 text-xs';
            statusDot.className = 'w-1.5 h-1.5 rounded-full bg-emerald-400';
        } else {
            statusText.textContent = '该日无数据';
            statusText.className = 'text-amber-400 text-xs';
            statusDot.className = 'w-1.5 h-1.5 rounded-full bg-amber-400';
        }

        // 合并两类信号（renderSignalPool 内部会 filter）
        const allSignals = [...(data.signals || []), ...(data.ma10_signals || [])];
        return {
            _hasData: !!data.has_data,
            _hasMacro: !!data.traffic,
            _hasSignals: allSignals.length > 0,
            _nearestDate: data.date,
            _isExact: !!data.has_data,
            pipeline: { run_time: data.generated_at || data.date + ' 18:30:00', status: 'ok' },
            indices: data.indices || [],
            traffic: data.traffic || {},
            breadth: data.breadth || [],
            amountHistory: data.amountHistory || [],
            style: data.style || {},
            market_summary: data.market_summary || 'AI 总结暂未生成',
            theme_clusters: data.theme_clusters || null,
            top100_continuity: data.top100_continuity || null,
            signal_feedback: data.signal_feedback || null,
            signal_pool_summary: data.signal_pool_summary || '信号池 AI 总结暂未生成',
            signals: allSignals,
            xueqiu_summaries: data.xueqiu_summaries || [],
            kline_data: data.kline_data || {},
            rs_data: data.rs_data || {},
        };
    } catch (e) {
        console.error('[AlphaRadar] 请求 /api/report 异常:', e);
        return null;
    }
}

// ── theme_clusters JSON 安全解析 ─────────────────────────
function parseThemeClusters(jsonText) {
    if (!jsonText) return null;
    try {
        const parsed = typeof jsonText === 'string' ? JSON.parse(jsonText) : jsonText;
        return Array.isArray(parsed) ? parsed : (parsed.clusters || null);
    } catch(e) {
        console.warn('[AlphaRadar] theme_clusters 解析失败:', e.message);
        return null;
    }
}

function formatAxisDate(v) {
    if (!v) return '';
    const s = String(v);
    if (s.length === 8 && /^\d{8}$/.test(s)) {
        return s.slice(4, 6) + '-' + s.slice(6, 8);
    }
    return s.length >= 10 ? s.slice(5, 10) : s.slice(5);
}


// ── K 线 / RS 数据：优先读当日缓存，缺失时按需请求 /api/kline ──

async function fetchKlineData(tsCode) {
    let klineData = currentReportRaw?.kline_data?.[tsCode];
    let rsData = currentReportRaw?.rs_data?.[tsCode];

    if (!klineData || klineData.length === 0) {
        try {
            const url = `/api/kline?ts_code=${encodeURIComponent(tsCode)}&date=${encodeURIComponent(currentDate)}`;
            const resp = await fetch(url, { cache: 'no-store' });
            if (resp.ok) {
                const json = await resp.json();
                klineData = json.kline || [];
                rsData = json.rs || [];
                if (currentReportRaw) {
                    currentReportRaw.kline_data = currentReportRaw.kline_data || {};
                    currentReportRaw.rs_data = currentReportRaw.rs_data || {};
                    currentReportRaw.kline_data[tsCode] = klineData;
                    currentReportRaw.rs_data[tsCode] = rsData;
                }
            }
        } catch (e) {
            console.warn('[AlphaRadar] 按需拉取 K 线失败:', tsCode, e);
        }
    }

    if (!klineData || klineData.length === 0) {
        console.warn('[AlphaRadar] 本地数据库无 ' + tsCode + ' K线数据');
        return null;
    }

    const dates = klineData.map(r => r.date);
    const klines = klineData.map(r => [r.open, r.close, r.low, r.high]);
    const volumes = klineData.map(r => r.vol);
    const ma5 = klineData.map(r => (r.ma5 != null ? r.ma5 : null));
    const ma10 = klineData.map(r => (r.ma10 != null ? r.ma10 : null));
    const ma20 = klineData.map(r => (r.ma20 != null ? r.ma20 : null));
    const volMa5 = klineData.map(r => (r.vol_ma5 != null ? r.vol_ma5 : null));

    const rsMap = {};
    if (rsData) {
        rsData.forEach(r => { rsMap[r.date] = r.rs; });
    }
    const rsValues = dates.map(d => rsMap[d] ?? null);

    console.log('[AlphaRadar] 本地 K线: ' + tsCode + ' ' + klineData.length + ' 天');
    return { dates, klines, volumes, rsValues, ma5, ma10, ma20, volMa5 };
}

