/**
 * VeriDesk Beginner-First UX Helpers (M7)
 * - Accessible financial term toggletips (zero innerHTML, offline-safe, keyboard Escape/Tab/Enter)
 * - Indian Lakh/Crore currency formatter preserving exact audited amounts
 * - Natural-frequency probability formatter ("About 6 out of 10 times (61.5%)")
 * - Searchable & grouped company selector filter
 */

export const TERM_GLOSSARY = {
  en: {
    edgar: {
      label: 'EDGAR',
      title: 'SEC EDGAR official filings',
      body: 'EDGAR is the official U.S. government database where companies like ICICI Bank and HDFC Bank file legally reviewed annual financial reports (Form 20-F).',
    },
    eps: {
      label: 'EPS',
      title: 'Earnings Per Share (EPS)',
      body: 'How much profit a company earned for each single share during the year. Higher EPS means more profit per share.',
    },
    benchmark: {
      label: 'Benchmark',
      title: 'Market benchmark (NIFTY50)',
      body: 'A standard market yardstick—like the NIFTY 50 index—used to check whether a stock performed better or worse than the broader market.',
    },
    forecast: {
      label: 'Forecast',
      title: 'Historical probability estimate',
      body: 'An estimate based strictly on past price windows—not a crystal ball or investment advice. When data is too small or unverified, VeriDesk stops and says so.',
    },
    backtesting: {
      label: 'Backtesting',
      title: 'Practice history simulation (Backtest)',
      body: 'Testing how a set of simple rules would have performed on past fictional practice data, including realistic trading fees—not a guarantee of future returns.',
    },
    indian_gaap: {
      label: 'Indian GAAP',
      title: 'Indian accounting rules',
      body: 'Accounting rules used in India. Because rules differ from U.S. GAAP, you should not mix Indian GAAP numbers directly with U.S. GAAP numbers.',
    },
    us_gaap: {
      label: 'U.S. GAAP',
      title: 'U.S. accounting rules',
      body: 'Accounting rules used in the United States. HDFC Bank reports its SEC Form 20-F figures under U.S. GAAP.',
    },
    nav: {
      label: 'NAV',
      title: 'Portfolio value (NAV)',
      body: 'Net Asset Value—the total value of the cash and investments held in this practice portfolio.',
    },
    drawdown: {
      label: 'Max drawdown',
      title: 'Worst drop (Max drawdown)',
      body: 'The biggest percentage fall from a peak to a low point during the simulation—a simple way to see worst-case downside.',
    },
    brier: {
      label: 'Brier score',
      title: 'Accuracy score (Brier score)',
      body: 'Measures how well probability estimates match real outcomes. Lower is better (0 is perfect, 0.25 is like flipping a coin).',
    },
    calibration: {
      label: 'Calibration',
      title: 'Honest odds check (Calibration)',
      body: 'Checks whether events predicted with "70% chance" actually happen roughly 7 out of 10 times.',
    },
  },
  hi: {
    edgar: {
      label: 'EDGAR',
      title: 'SEC EDGAR आधिकारिक फाइलिंग',
      body: 'EDGAR अमेरिकी सरकार का आधिकारिक डेटाबेस है जहाँ ICICI Bank और HDFC Bank जैसी कंपनियाँ कानूनी रूप से जाँची गई वार्षिक वित्तीय रिपोर्ट (Form 20-F) जमा करती हैं।',
    },
    eps: {
      label: 'EPS',
      title: 'प्रति शेयर आय (EPS)',
      body: 'पूरे साल में कंपनी ने हर एक शेयर पर कितना मुनाफा कमाया। ज़्यादा EPS का मतलब है प्रति शेयर ज़्यादा लाभ।',
    },
    benchmark: {
      label: 'Benchmark',
      title: 'बाज़ार मानक (NIFTY50)',
      body: 'NIFTY 50 जैसा एक मानक पैमाना जिससे देखा जाता है कि किसी शेयर का प्रदर्शन पूरे बाज़ार से बेहतर रहा या कमज़ोर।',
    },
    forecast: {
      label: 'Forecast',
      title: 'ऐतिहासिक संभावना अनुमान',
      body: 'सिर्फ़ पिछले डेटा पर आधारित अनुमान—कोई भविष्यवाणी या निवेश सलाह नहीं। डेटा कम या अधूरा होने पर VeriDesk साफ बता देता है।',
    },
    backtesting: {
      label: 'Backtesting',
      title: 'अभ्यास इतिहास परीक्षण (Backtest)',
      body: 'काल्पनिक अभ्यास डेटा पर पुराने समय में नियमों और ट्रेडिंग शुल्क के साथ कैसा नतीजा रहता—यह भविष्य के मुनाफे की गारंटी नहीं है।',
    },
    indian_gaap: {
      label: 'Indian GAAP',
      title: 'भारतीय लेखांकन नियम',
      body: 'भारत में उपयोग होने वाले लेखांकन नियम। इनकी तुलना सीधे U.S. GAAP आँकड़ों से नहीं की जानी चाहिए।',
    },
    us_gaap: {
      label: 'U.S. GAAP',
      title: 'अमेरिकी लेखांकन नियम',
      body: 'अमेरिका में उपयोग होने वाले लेखांकन नियम। HDFC Bank अपनी Form 20-F रिपोर्ट U.S. GAAP के तहत देता है।',
    },
    nav: {
      label: 'NAV',
      title: 'पोर्टफोलियो मूल्य (NAV)',
      body: 'नेट एसेट वैल्यू—इस अभ्यास पोर्टफोलियो में मौजूद नकदी और निवेश का कुल मूल्य।',
    },
    drawdown: {
      label: 'Max drawdown',
      title: 'सबसे बड़ी गिरावट (Max drawdown)',
      body: 'अभ्यास अवधि के दौरान ऊँचाई से निचले स्तर तक आई सबसे बड़ी प्रतिशत गिरावट।',
    },
    brier: {
      label: 'Brier score',
      title: 'सटीकता स्कोर (Brier score)',
      body: 'यह जाँचता है कि संभावना अनुमान असल नतीजों से कितने मेल खाते हैं। कम स्कोर बेहतर होता है।',
    },
    calibration: {
      label: 'Calibration',
      title: 'संभावना जाँच (Calibration)',
      body: 'यह देखता है कि 70% संभावना वाली घटनाएँ असल में लगभग 10 में से 7 बार होती हैं या नहीं।',
    },
  },
  bn: {
    edgar: {
      label: 'EDGAR',
      title: 'SEC EDGAR অফিসিয়াল ফাইলিং',
      body: 'EDGAR হলো যুক্তরাষ্ট্র সরকারের অফিসিয়াল ডেটাবেস, যেখানে ICICI Bank এবং HDFC Bank-এর মতো কোম্পানিগুলো যাচাইকৃত বার্ষিক আর্থিক প্রতিবেদন (Form 20-F) জমা দেয়।',
    },
    eps: {
      label: 'EPS',
      title: 'শেয়ারপ্রতি আয় (EPS)',
      body: 'এক বছরে একটি কোম্পানি প্রতিটি শেয়ারের বিপরীতে কত টাকা মুনাফা করেছে। বেশি EPS মানে শেয়ারপ্রতি বেশি আয়।',
    },
    benchmark: {
      label: 'Benchmark',
      title: 'বাজারের মানদণ্ড (NIFTY50)',
      body: 'NIFTY 50-এর মতো একটি মানদণ্ড, যা দিয়ে দেখা হয় কোনো শেয়ার সাধারণ বাজারের চেয়ে ভালো না খারাপ করেছে।',
    },
    forecast: {
      label: 'Forecast',
      title: 'ঐতিহাসিক সম্ভাবনার অনুমান',
      body: 'শুধুই অতীতের তথ্যের ওপর ভিত্তি করে অনুমান—এটি বিনিয়োগ পরামর্শ নয়। তথ্য কম থাকলে VeriDesk স্পষ্ট জানিয়ে দেয়।',
    },
    backtesting: {
      label: 'Backtesting',
      title: 'অনুশীলন ইতিহাস পরীক্ষা (Backtest)',
      body: 'কাল্পনিক অনুশীলন ডেটা ও ট্রেডিং ফি ধরে অতীতে কোনো নিয়ম কেমন ফল দিত তার পরীক্ষা—ভবিষ্যতের নিশ্চয়তা নয়।',
    },
    indian_gaap: {
      label: 'Indian GAAP',
      title: 'ভারতীয় হিসাববিজ্ঞান নিয়ম',
      body: 'ভারতে ব্যবহৃত হিসাবের নিয়ম। U.S. GAAP-এর তথ্যের সাথে সরাসরি এর তুলনা করা উচিত নয়।',
    },
    us_gaap: {
      label: 'U.S. GAAP',
      title: 'মার্কিন হিসাববিজ্ঞান নিয়ম',
      body: 'যুক্তরাষ্ট্রে ব্যবহৃত হিসাবের নিয়ম। HDFC Bank তার Form 20-F তথ্য U.S. GAAP অনুযায়ী প্রকাশ করে।',
    },
    nav: {
      label: 'NAV',
      title: 'পোর্টফোলিও মূল্য (NAV)',
      body: 'নেট অ্যাসেট ভ্যালু—এই অনুশীলন পোর্টফোলিওতে থাকা নগদ ও বিনিয়োগের মোট মূল্য।',
    },
    drawdown: {
      label: 'Max drawdown',
      title: 'সর্বোচ্চ পতন (Max drawdown)',
      body: 'অনুশীলনের সময় সর্বোচ্চ চূড়া থেকে সর্বনিম্ন অবস্থানে শতকরা কতটুকু পতন হয়েছিল তার পরিমাপ।',
    },
    brier: {
      label: 'Brier score',
      title: 'নির্ভুলতা স্কোর (Brier score)',
      body: 'সম্ভাবনার অনুমান বাস্তব ফলাফলের সাথে কতটা মেলে তা মাপে। কম স্কোর মানে বেশি ভালো।',
    },
    calibration: {
      label: 'Calibration',
      title: 'সম্ভাবনা যাচাই (Calibration)',
      body: '৭০% সম্ভাবনার কথা বলা হলে ঘটনাগুলো বাস্তবে ১০ বারের মধ্যে প্রায় ৭ বার ঘটে কি না তা পরীক্ষা করে।',
    },
  },
};

function currentLangCode() {
  if (typeof document !== 'undefined' && document.documentElement?.lang) {
    const lang = document.documentElement.lang.toLowerCase();
    if (lang === 'hi' || lang === 'bn') return lang;
  }
  return 'en';
}

export function getGlossaryEntry(termKey, lang = currentLangCode()) {
  const dict = TERM_GLOSSARY[lang] || TERM_GLOSSARY.en;
  return dict[termKey] || TERM_GLOSSARY.en[termKey] || null;
}

/**
 * Formats an exact INR rupee amount in readable Indian Lakh / Crore notation
 * while keeping the exact audited value available alongside it.
 *
 * Examples:
 * - 1952184591000 -> { compact: '₹1.95 lakh crore', exact: '₹1,95,218.46 crore (1,952,184,591,000 INR)' }
 * - 100000 -> { compact: '₹1 lakh', exact: '₹1,00,000.00' }
 */
export function formatIndianCurrencyCompact(rupeesInput, options = {}) {
  const num = Number(rupeesInput);
  if (!Number.isFinite(num)) {
    return { compact: '—', exact: '—', combined: '—' };
  }
  const abs = Math.abs(num);
  const sign = num < 0 ? '−' : '';
  const exactDecimals = options.exactDecimals ?? (abs >= 1e7 && Number.isInteger(num) ? 0 : 2);
  const exactInr = `${sign}₹${abs.toLocaleString('en-IN', {
    minimumFractionDigits: exactDecimals,
    maximumFractionDigits: exactDecimals,
  })}`;

  let compact = exactInr;
  if (abs >= 1e12) {
    // 1 lakh crore = 1e12 INR
    const lakhCrore = abs / 1e12;
    compact = `${sign}₹${lakhCrore.toFixed(2).replace(/\.00$/, '')} lakh crore`;
  } else if (abs >= 1e7) {
    // 1 crore = 1e7 INR
    const crore = abs / 1e7;
    const isWholeCrore = Math.abs(crore - Math.round(crore)) < 0.005;
    const decimals = crore >= 100000 || isWholeCrore ? 0 : 2;
    compact = `${sign}₹${crore.toLocaleString('en-IN', {
      minimumFractionDigits: decimals,
      maximumFractionDigits: decimals,
    })} crore`;
  } else if (abs >= 1e5) {
    // 1 lakh = 1e5 INR
    const lakh = abs / 1e5;
    const isWhole = Math.abs(lakh - Math.round(lakh)) < 0.005;
    compact = `${sign}₹${isWhole ? Math.round(lakh) : lakh.toFixed(2).replace(/0$/, '')} lakh`;
  }

  return {
    compact,
    exact: exactInr,
    combined: compact === exactInr ? exactInr : `${compact} (${exactInr})`,
  };
}

export function formatPaiseCompact(paiseInput) {
  if (paiseInput === null || paiseInput === undefined || Number.isNaN(Number(paiseInput))) {
    return { compact: '—', exact: '—', combined: '—' };
  }
  const rupees = Number(paiseInput) / 100;
  return formatIndianCurrencyCompact(rupees, { exactDecimals: 2 });
}

/**
 * Formats probability p (0..1) into beginner-friendly natural frequency:
 * e.g. p=0.5333 -> "About 5 out of 10 times (53.3%)"
 */
export function formatNaturalFrequency(p, k = null, n = null) {
  const num = Number(p);
  if (p === null || p === undefined || Number.isNaN(num)) {
    return 'Not enough data yet';
  }
  const outOf10 = Math.max(0, Math.min(10, Math.round(num * 10)));
  const pct = `${(num * 100).toFixed(1)}%`;
  const countSuffix = k != null && n != null ? ` · ${k} of ${n} past periods` : '';
  return `About ${outOf10} out of 10 times (${pct})${countSuffix}`;
}

let activeTipPopover = null;
let activeTipButton = null;
let globalTipListenersBound = false;
let tipSeq = 0;

function closeActiveTooltip(restoreFocus = false) {
  if (activeTipPopover) {
    activeTipPopover.hidden = true;
    activeTipPopover.classList.remove('term-tip-popover--align-right');
  }
  if (activeTipButton) {
    activeTipButton.setAttribute('aria-expanded', 'false');
    if (restoreFocus && typeof activeTipButton.focus === 'function') {
      activeTipButton.focus();
    }
  }
  activeTipPopover = null;
  activeTipButton = null;
}

function bindGlobalTipListeners() {
  if (globalTipListenersBound || typeof document === 'undefined') return;
  globalTipListenersBound = true;

  document.addEventListener?.('click', (e) => {
    if (!activeTipPopover) return;
    const target = e.target;
    if (activeTipButton?.contains?.(target) || activeTipPopover?.contains?.(target)) return;
    closeActiveTooltip(false);
  });

  document.addEventListener?.('keydown', (e) => {
    if (e.key === 'Escape' && activeTipPopover) {
      closeActiveTooltip(true);
    }
  });
}

function positionPopoverSafe(popover, button) {
  popover.classList.remove('term-tip-popover--align-right');
  if (typeof window === 'undefined' || !popover.getBoundingClientRect || !button.getBoundingClientRect) return;
  const vw = window.innerWidth || 1280;
  const bRect = button.getBoundingClientRect();
  if (bRect.left > vw * 0.55) {
    popover.classList.add('term-tip-popover--align-right');
  }
}

const METRIC_LABELS = {
  eps_basic: 'Basic earnings per share (EPS)',
  net_profit: 'Net profit',
  total_assets: 'Total assets',
  total_deposits: 'Total deposits',
  net_loans: 'Net loans',
  interest_income: 'Interest income',
  interest_expense: 'Interest expense',
  net_interest_income: 'Net interest income',
  operating_profit: 'Operating profit',
  shareholders_equity: "Shareholders' equity",
};

const COMPANY_DISPLAY_NAMES = {
  ICICIBANK: 'ICICI Bank',
  HDFCBANK: 'HDFC Bank',
  FICT_IND_01: 'Vanguard Synthetic Engineering (Practice)',
  FICT_FIN_01: 'Deccan Fictional Finance (Practice)',
  FICT_IND_02: 'Aravalli Synthetic Components (Practice)',
};

/**
 * Formats an ISO timestamp into a clean human-readable date (e.g. "29 Jul 2026"),
 * falling back cleanly if the input is unparseable.
 */
export function formatHumanDate(isoStr) {
  if (!isoStr || typeof isoStr !== 'string') return '—';
  const ts = Date.parse(isoStr);
  if (!Number.isFinite(ts)) return isoStr;
  return new Date(ts).toLocaleDateString('en-GB', {
    day: '2-digit',
    month: 'short',
    year: 'numeric',
    timeZone: 'UTC',
  });
}

/**
 * Turns an internal claim verification reason string into plain consumer language
 * with Indian Lakh/Crore notation while preserving exact numeric figures.
 */
export function humanizeClaimReason(raw) {
  if (!raw) return '';
  const text = String(raw).trim();
  // Match backend format: "Matches admitted claim <id>: <TICKER> <metric_id> (<FY>, <Basis>; <Scope>) = <num> <unit>."
  const m = /^Matches admitted claim\s+\S+:\s+(\S+)\s+(\S+)\s+\(([^)]+)\)\s*=\s*([0-9.,-]+)\s*([^\s.]+)\.?$/i.exec(text);
  if (m) {
    const [, ticker, metricId, contextStr, rawVal, unit] = m;
    const companyName = COMPANY_DISPLAY_NAMES[ticker.toUpperCase()] || ticker;
    const metricLabel = METRIC_LABELS[metricId.toLowerCase()] || metricId.replace(/_/g, ' ');
    const numericVal = Number(rawVal.replace(/,/g, ''));
    let displayVal = `${rawVal} ${unit}`;
    if (unit.toUpperCase() === 'INR' && Number.isFinite(numericVal) && Math.abs(numericVal) >= 1e5) {
      const compact = formatIndianCurrencyCompact(numericVal, { exactDecimals: 0 });
      displayVal = `${compact.compact} (${Number(numericVal).toLocaleString('en-IN')} INR)`;
    } else if (/inr\/share/i.test(unit) && Number.isFinite(numericVal)) {
      displayVal = `₹${numericVal} per share`;
    }
    return `Confirmed in ${companyName}'s verified report (${contextStr}): ${metricLabel} is ${displayVal}.`;
  }
  return text;
}

/**
 * Replaces raw long external URLs with a descriptive consumer-friendly link label.
 */
export function formatDescriptiveSourceLabel(url, sourceId = '', lang = currentLangCode()) {
  const safeUrl = String(url || '').toLowerCase();
  const labels = {
    en: {
      sec: 'Read official SEC Form 20-F filing ↗',
      rbi: 'View Reserve Bank of India (RBI) notice ↗',
      generic: 'Open official source page ↗',
    },
    hi: {
      sec: 'आधिकारिक SEC Form 20-F फाइलिंग पढ़ें ↗',
      rbi: 'भारतीय रिज़र्व बैंक (RBI) परिपत्र देखें ↗',
      generic: 'आधिकारिक स्रोत पृष्ठ खोलें ↗',
    },
    bn: {
      sec: 'অফিসিয়াল SEC Form 20-F ফাইলিং দেখুন ↗',
      rbi: 'ভারতীয় রিজার্ভ ব্যাংক (RBI) বিজ্ঞপ্তি দেখুন ↗',
      generic: 'অফিসিয়াল উৎস পৃষ্ঠা খুলুন ↗',
    },
  };
  const dict = labels[lang] || labels.en;
  if (safeUrl.includes('sec.gov') || String(sourceId).toLowerCase() === 'sec_edgar') {
    return dict.sec;
  }
  if (safeUrl.includes('rbi.org.in') || String(sourceId).toLowerCase().includes('rbi')) {
    return dict.rbi;
  }
  return dict.generic;
}

function buildInfoSvgIcon() {
  if (typeof document.createElementNS !== 'function') {
    const span = document.createElement('span');
    span.textContent = 'i';
    span.setAttribute?.('aria-hidden', 'true');
    return span;
  }
  const svgNs = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(svgNs, 'svg');
  svg.setAttribute('viewBox', '0 0 16 16');
  svg.setAttribute('fill', 'none');
  svg.setAttribute('stroke', 'currentColor');
  svg.setAttribute('stroke-width', '1.5');
  svg.setAttribute('stroke-linecap', 'round');
  svg.setAttribute('aria-hidden', 'true');
  svg.setAttribute('class', 'term-tip-icon');

  const circle = document.createElementNS(svgNs, 'circle');
  circle.setAttribute('cx', '8');
  circle.setAttribute('cy', '8');
  circle.setAttribute('r', '6.25');

  const stem = document.createElementNS(svgNs, 'path');
  stem.setAttribute('d', 'M8 7.2v3.6');

  const dot = document.createElementNS(svgNs, 'circle');
  dot.setAttribute('cx', '8');
  dot.setAttribute('cy', '4.9');
  dot.setAttribute('r', '0.65');
  dot.setAttribute('fill', 'currentColor');
  dot.setAttribute('stroke', 'none');

  svg.appendChild(circle);
  svg.appendChild(stem);
  svg.appendChild(dot);
  return svg;
}

/**
 * Programmatically builds an accessible toggletip widget without innerHTML.
 */
export function createTermTip(termKey, labelOverride = null) {
  bindGlobalTipListeners();
  const lang = currentLangCode();
  const entry = getGlossaryEntry(termKey, lang);
  if (!entry) return document.createTextNode(labelOverride || termKey);

  const wrap = document.createElement('span');
  wrap.className = 'term-tip-wrap';
  wrap.dataset.termTip = termKey;

  if (labelOverride) {
    const lbl = document.createElement('span');
    lbl.className = 'term-tip-label';
    lbl.textContent = labelOverride;
    wrap.appendChild(lbl);
  }

  tipSeq += 1;
  const popId = `term-tip-pop-${termKey}-${tipSeq}`;

  const ariaPrefix = lang === 'hi' ? `${entry.label} के बारे में जानें` : lang === 'bn' ? `${entry.label} সম্পর্কে জানুন` : `Explain ${entry.label}`;

  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = 'term-tip-btn';
  btn.appendChild(buildInfoSvgIcon());
  btn.setAttribute('aria-label', ariaPrefix);
  btn.setAttribute('aria-expanded', 'false');
  btn.setAttribute('aria-controls', popId);

  const pop = document.createElement('span');
  pop.id = popId;
  pop.className = 'term-tip-popover';
  pop.setAttribute('role', 'tooltip');
  pop.hidden = true;

  const titleEl = document.createElement('strong');
  titleEl.className = 'term-tip-title';
  titleEl.textContent = entry.title;

  const bodyEl = document.createElement('span');
  bodyEl.className = 'term-tip-body';
  bodyEl.textContent = entry.body;

  pop.appendChild(titleEl);
  pop.appendChild(bodyEl);

  btn.addEventListener('click', (e) => {
    e.stopPropagation();
    const isOpening = pop.hidden;
    closeActiveTooltip(false);
    if (isOpening) {
      pop.hidden = false;
      btn.setAttribute('aria-expanded', 'true');
      activeTipPopover = pop;
      activeTipButton = btn;
      positionPopoverSafe(pop, btn);
    }
  });

  wrap.appendChild(btn);
  wrap.appendChild(pop);
  return wrap;
}

/**
 * Hydrates declarative `[data-term-tip]` placeholders in static HTML pages.
 */
export function hydrateTermTips(root = typeof document !== 'undefined' ? document : null) {
  if (!root || typeof root.querySelectorAll !== 'function') return;
  bindGlobalTipListeners();
  const lang = currentLangCode();
  const nodes = root.querySelectorAll('[data-term-tip]');
  nodes.forEach((node) => {
    const termKey = node.getAttribute('data-term-tip');
    const entry = getGlossaryEntry(termKey, lang);
    if (!entry) return;

    const ariaPrefix = lang === 'hi' ? `${entry.label} के बारे में जानें` : lang === 'bn' ? `${entry.label} সম্পর্কে জানুন` : `Explain ${entry.label}`;

    const existingBtn = node.querySelector?.('.term-tip-btn');
    const existingPop = node.querySelector?.('.term-tip-popover');
    if (existingBtn && existingPop) {
      existingBtn.setAttribute('aria-label', ariaPrefix);
      const t = existingPop.querySelector('.term-tip-title');
      const b = existingPop.querySelector('.term-tip-body');
      if (t) t.textContent = entry.title;
      if (b) b.textContent = entry.body;
      return;
    }

    while (node.firstChild) node.removeChild(node.firstChild);
    const built = createTermTip(termKey);
    while (built.firstChild) node.appendChild(built.firstChild);
    node.classList.add('term-tip-wrap');
  });
}

/**
 * Filters options inside a <select> from a paired search input,
 * preserving optgroup headers and hiding empty groups cleanly.
 */
export function filterCompanySelect(selectEl, query, statusEl = null) {
  if (!selectEl) return;
  const q = String(query || '').trim().toLowerCase();
  const children = Array.from(selectEl.children || []);
  let visibleCount = 0;

  const matchesOption = (opt) => {
    if (!q) return true;
    const text = `${opt.textContent || ''} ${opt.value || ''} ${opt.dataset?.companyGroup || ''}`.toLowerCase();
    return text.includes(q);
  };

  children.forEach((child) => {
    if (child.tagName === 'OPTGROUP') {
      const opts = Array.from(child.children || []);
      let groupVisible = 0;
      opts.forEach((opt) => {
        const match = matchesOption(opt);
        opt.hidden = !match;
        if (match) {
          groupVisible += 1;
          visibleCount += 1;
        }
      });
      child.hidden = groupVisible === 0;
    } else if (child.tagName === 'OPTION') {
      if (!child.value) {
        // Keep optional blank option ("All companies / Auto-detect") visible when search is empty
        child.hidden = Boolean(q);
      } else {
        const match = matchesOption(child);
        child.hidden = !match;
        if (match) visibleCount += 1;
      }
    }
  });

  if (statusEl) {
    statusEl.textContent = q
      ? `${visibleCount} ${visibleCount === 1 ? 'company' : 'companies'} matching "${query.trim()}"`
      : '';
  }
}

export function bindCompanySearch(inputEl, selectEl, statusEl = null) {
  if (!inputEl || !selectEl) return;
  inputEl.addEventListener('input', () => {
    filterCompanySelect(selectEl, inputEl.value, statusEl);
  });
}

if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
  document.addEventListener('DOMContentLoaded', () => {
    hydrateTermTips(document);
  });
  window?.addEventListener?.('veridesk:lang-changed', () => {
    hydrateTermTips(document);
  });
}
