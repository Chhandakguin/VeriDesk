/**
 * VeriDesk Multilingual Accessibility Layer (M2-6 / R10)
 *
 * Supports English (en), Hindi (hi), and Bengali (bn).
 * Stores ephemeral language choice strictly in memory + URL query param (?lang=en|hi|bn).
 * Never uses localStorage, sessionStorage, or innerHTML.
 * Preserves all numbers, INR amounts, percentages, dates, tickers (ICICIBANK, HDFCBANK, FICT_*),
 * claim IDs, hashes, and code identifiers untouched (numeric invariance).
 */

export const SUPPORTED_LANGS = ['en', 'hi', 'bn'];

let currentLang = 'en';
const listeners = new Set();

export const TRANSLATIONS = {
  en: {
    'lang.label': 'Language',
    'lang.notice': '',
    'nav.research': 'Research',
    'nav.market_lab': 'Market Lab',
    'nav.methodology': 'Methodology',
    'nav.about': 'About',
    'nav.open_workspace': 'Open workspace',
    'auth.access_research': 'Access research',
    'auth.session_active': 'Session active',
    'auth.guest_btn': 'Continue as Guest (no passcode)',
    'auth.passcode_divider': 'Or sign in with demo access code',
    'home.hero_sub': 'Autonomous financial research. Independent checks. Evidence behind every decision.',
    'home.cta_guest': 'Continue as Guest',
    'home.cta_workspace': 'Start researching',
    'home.cta_filings': 'Inspect EDGAR filings',
    'home.journeys_heading': 'Three ways to inspect VeriDesk',
    'home.journeys_lead': 'Start by verifying a specific financial claim, inspect real FY2026 EDGAR bank filings, or run the full research committee and shock lab.',
    'journey1.title': '1. Verify a Financial Claim',
    'journey1.desc': 'Test any financial claim against verified FY2026 ICICI Bank & HDFC Bank filings or synthetic fixtures, with mixed-claim splitting and prompt-injection screening.',
    'journey1.cta': 'Verify a claim below',
    'journey2.title': '2. Inspect Real EDGAR Bank Evidence',
    'journey2.desc': 'Explore reconciled ICICI Bank (Indian GAAP) and HDFC Bank (U.S. GAAP) Form 20-F facts with exact table/row locators and explicit unverified gaps.',
    'journey2.cta': 'Open Filings Explorer',
    'journey3.title': '3. Research, Calibration & Shock Lab',
    'journey3.desc': 'Run deterministic forecasting, walk-forward calibration, 100,000 INR paper-portfolio governance, and controlled Market Shock replay.',
    'journey3.cta': 'Explore Workspace & Lab',
    'claim.title': 'Claim-First Verifier',
    'claim.subtitle': 'Screen a financial claim deterministically or with synthetic-only live AI synthesis. Missing evidence returns Unverified, never Contradicted.',
    'claim.input_label': 'Financial claim to verify (3–2,000 characters)',
    'claim.company_label': 'Company filter (optional)',
    'claim.asof_label': 'Point-in-time as-of date (optional)',
    'claim.mode_label': 'Execution mode',
    'claim.url_label': 'Allowlisted source URL (optional, https://)',
    'claim.replay_label': 'Replay verification ID',
    'claim.fallback_label': 'Allow Groq fallback if Gemini fails (live synthetic-only)',
    'claim.submit': 'Verify claim',
    'claim.verifying': 'Verifying claim…',
    'claim.empty_title': 'No claim verified yet',
    'claim.empty_desc': 'Enter a financial claim above or pick a verified/contradicted/injection sample preset to inspect citations and sub-claim breakdowns.',
    'claim.loading': 'Verifying claim against admitted filings and fixtures…',
    'claim.blocked_alt': 'Permitted alternative: switch to Offline deterministic mode or Fictional demonstration fixture data.',
    'claim.unverified_note': 'Unverified means no admitted source confirmed or refuted this assertion — missing evidence is never treated as contradiction.',
    'filings.title': 'Real SEC EDGAR Bank Evidence (FY2026)',
    'filings.subtitle': 'Reconciled Form 20-F metrics for ICICIBANK (Indian GAAP) and HDFCBANK (U.S. GAAP) with exact table/row passage locators.',
    'filings.reload': 'Refresh filings',
    'filings.loading': 'Loading reconciled SEC EDGAR bank filings…',
    'filings.empty': 'Open EDGAR Filings to inspect reconciled FY2026 metrics for ICICIBANK and HDFCBANK.',
    'filings.unverified_heading': 'Unverified & Excluded Metrics Notice',
    'calibration.title': 'Walk-Forward Calibration & Synthetic Paper Backtest',
    'calibration.badge': 'SYNTHETIC FIXTURE — Educational Research Only',
    'calibration.loading': 'Loading synthetic walk-forward calibration and paper backtest…',
    'research.title': 'Research Workspace',
    'tab.claims': 'Claim verifier',
    'tab.filings': 'EDGAR Filings',
    'tab.overview': 'Overview',
    'tab.report': 'Research report',
    'tab.committee': 'AI committee',
    'tab.evidence': 'Evidence centre',
    'tab.portfolio': 'Paper portfolio',
    'market_lab.title': 'Market Shock Laboratory',
    'methodology.title': 'Methodology',
    'about.title': 'About & Transparency',
    'footer.explore': 'Explore',
    'footer.transparency': 'Transparency',
    'footer.tagline': 'Intelligence, verified.',
    'footer.disclaimer': 'Educational financial research and paper simulation only. VeriDesk does not provide personalized investment advice, SEBI-registered recommendations, or brokerage execution.',
    'state.pending': 'Pending',
    'state.blocked': 'Blocked by rights or policy gate',
    'state.failed': 'Request failed',
  },
  hi: {
    'lang.label': 'भाषा',
    'lang.notice': 'मशीनी अनुवाद — मालिक द्वारा मानव समीक्षा लंबित। सभी संख्याएँ, INR राशि, प्रतिशत, तिथियाँ और टिकर (ICICIBANK, HDFCBANK, FICT_*) अपरिवर्तित हैं।',
    'nav.research': 'शोध कार्यक्षेत्र',
    'nav.market_lab': 'मार्केट लैब',
    'nav.methodology': 'कार्यप्रणाली',
    'nav.about': 'परिचय',
    'nav.open_workspace': 'कार्यक्षेत्र खोलें',
    'auth.access_research': 'शोध एक्सेस',
    'auth.session_active': 'सत्र सक्रिय',
    'auth.guest_btn': 'अतिथि के रूप में जारी रखें (बिना पासकोड)',
    'auth.passcode_divider': 'या डेमो एक्सेस कोड से साइन इन करें',
    'home.hero_sub': 'स्वायत्त वित्तीय शोध। स्वतंत्र जांच। हर निर्णय के पीछे प्रमाण।',
    'home.cta_guest': 'अतिथि के रूप में शुरू करें',
    'home.cta_workspace': 'शोध शुरू करें',
    'home.cta_filings': 'EDGAR फाइलिंग देखें',
    'home.journeys_heading': 'VeriDesk को परखने के तीन मार्ग',
    'home.journeys_lead': 'किसी वित्तीय दावे की जांच से शुरू करें, वास्तविक FY2026 EDGAR बैंक फाइलिंग देखें, या पूर्ण शोध समिति और शॉक लैब चलाएं।',
    'journey1.title': '1. वित्तीय दावे की जांच करें',
    'journey1.desc': 'ICICI Bank और HDFC Bank की सत्यापित FY2026 फाइलिंग या सिंथेटिक डेटा के विरुद्ध किसी भी वित्तीय दावे को परखें।',
    'journey1.cta': 'नीचे दावा जांचें',
    'journey2.title': '2. वास्तविक EDGAR बैंक प्रमाण देखें',
    'journey2.desc': 'सटीक तालिका/पंक्ति लोकेटर और असत्यापित अंतराल के साथ ICICI Bank (Indian GAAP) और HDFC Bank (U.S. GAAP) Form 20-F तथ्य देखें।',
    'journey2.cta': 'फाइलिंग एक्सप्लोरर खोलें',
    'journey3.title': '3. शोध, कैलिब्रेशन और शॉक लैब',
    'journey3.desc': 'नियतात्मक पूर्वानुमान, वॉक-फॉरवर्ड कैलिब्रेशन, 100,000 INR पेपर पोर्टफोलियो और नियंत्रित मार्केट शॉक रीप्ले चलाएं।',
    'journey3.cta': 'कार्यक्षेत्र और लैब देखें',
    'claim.title': 'क्लेम-फर्स्ट वेरिफायर (दावा सत्यापन)',
    'claim.subtitle': 'दावों की नियतात्मक या सिंथेटिक-ओनली लाइव AI जांच करें। प्रमाण न मिलने पर परिणाम Unverified होता है, Contradicted नहीं।',
    'claim.input_label': 'सत्यापित करने के लिए वित्तीय दावा (3–2,000 अक्षर)',
    'claim.company_label': 'कंपनी फ़िल्टर (वैकल्पिक)',
    'claim.asof_label': 'पॉइंट-इन-टाइम तिथि (वैकल्पिक)',
    'claim.mode_label': 'निष्पादन मोड',
    'claim.url_label': 'अनुमत स्रोत URL (वैकल्पिक, https://)',
    'claim.replay_label': 'रीप्ले सत्यापन ID',
    'claim.fallback_label': 'Gemini विफल होने पर Groq फ़ॉलबैक अनुमति दें (केवल सिंथेटिक)',
    'claim.submit': 'दावा सत्यापित करें',
    'claim.verifying': 'दावा सत्यापित हो रहा है…',
    'claim.empty_title': 'अभी कोई दावा सत्यापित नहीं हुआ',
    'claim.empty_desc': 'उद्धरण और उप-दावा विश्लेषण देखने के लिए ऊपर कोई वित्तीय दावा लिखें या नमूना चुनें।',
    'claim.loading': 'स्वीकृत फाइलिंग और डेटा के विरुद्ध दावे की जांच हो रही है…',
    'claim.blocked_alt': 'अनुमत विकल्प: ऑफलाइन नियतात्मक मोड या काल्पनिक प्रदर्शन डेटा पर स्विच करें।',
    'claim.unverified_note': 'Unverified का अर्थ है कि किसी स्वीकृत स्रोत ने इसकी पुष्टि या खंडन नहीं किया — प्रमाण का अभाव खंडन नहीं है।',
    'filings.title': 'वास्तविक SEC EDGAR बैंक प्रमाण (FY2026)',
    'filings.subtitle': 'सटीक तालिका/पंक्ति लोकेटर के साथ ICICIBANK (Indian GAAP) और HDFCBANK (U.S. GAAP) के Form 20-F आंकड़े।',
    'filings.reload': 'फाइलिंग रीफ्रेश करें',
    'filings.loading': 'SEC EDGAR बैंक फाइलिंग लोड हो रही हैं…',
    'filings.empty': 'ICICIBANK और HDFCBANK के FY2026 आंकड़े देखने के लिए EDGAR फाइलिंग खोलें।',
    'filings.unverified_heading': 'असत्यापित और बहिष्कृत मेट्रिक्स सूचना',
    'calibration.title': 'वॉक-फॉरवर्ड कैलिब्रेशन और सिंथेटिक पेपर बैकटेस्ट',
    'calibration.badge': 'SYNTHETIC FIXTURE — केवल शैक्षिक शोध हेतु',
    'calibration.loading': 'सिंथेटिक कैलिब्रेशन और पेपर बैकटेस्ट लोड हो रहा है…',
    'research.title': 'शोध कार्यक्षेत्र',
    'tab.claims': 'दावा सत्यापन',
    'tab.filings': 'EDGAR फाइलिंग',
    'tab.overview': 'सारांश',
    'tab.report': 'शोध रिपोर्ट',
    'tab.committee': 'AI समिति',
    'tab.evidence': 'प्रमाण केंद्र',
    'tab.portfolio': 'पेपर पोर्टफोलियो',
    'market_lab.title': 'मार्केट शॉक प्रयोगशाला',
    'methodology.title': 'कार्यप्रणाली',
    'about.title': 'परिचय और पारदर्शिता',
    'footer.explore': 'अन्वेषण करें',
    'footer.transparency': 'पारदर्शिता',
    'footer.tagline': 'बुद्धिमत्ता, सत्यापित।',
    'footer.disclaimer': 'केवल शैक्षिक वित्तीय शोध और पेपर सिमुलेशन। VeriDesk व्यक्तिगत निवेश सलाह या ब्रोकरेज सेवा प्रदान नहीं करता।',
    'state.pending': 'लंबित',
    'state.blocked': 'अधिकार या नीति गेट द्वारा अवरुद्ध',
    'state.failed': 'अनुरोध विफल रहा',
  },
  bn: {
    'lang.label': 'ভাষা',
    'lang.notice': 'মেশিন-অনূদিত — মালিকের মানবিক পর্যালোচনা বাকি। সমস্ত সংখ্যা, INR পরিমাণ, শতাংশ, তারিখ এবং টিকার (ICICIBANK, HDFCBANK, FICT_*) অপরিবর্তিত রয়েছে।',
    'nav.research': 'গবেষণা কর্মক্ষেত্র',
    'nav.market_lab': 'মার্কেট ল্যাব',
    'nav.methodology': 'পদ্ধতি',
    'nav.about': 'সম্পর্কে',
    'nav.open_workspace': 'কর্মক্ষেত্র খুলুন',
    'auth.access_research': 'গবেষণা অ্যাক্সেস',
    'auth.session_active': 'সেশন সক্রিয়',
    'auth.guest_btn': 'অতিথি হিসেবে চালিয়ে যান (পাসকোড ছাড়া)',
    'auth.passcode_divider': 'অথবা ডেমো অ্যাক্সেস কোড দিয়ে সাইন ইন করুন',
    'home.hero_sub': 'স্বায়ত্তশাসিত আর্থিক গবেষণা। স্বাধীন যাচাই। প্রতিটি সিদ্ধান্তের পেছনে প্রমাণ।',
    'home.cta_guest': 'অতিথি হিসেবে শুরু করুন',
    'home.cta_workspace': 'গবেষণা শুরু করুন',
    'home.cta_filings': 'EDGAR ফাইলিং দেখুন',
    'home.journeys_heading': 'VeriDesk ব্যবহারের তিনটি পথ',
    'home.journeys_lead': 'যেকোনো আর্থিক দাবি যাচাই দিয়ে শুরু করুন, বাস্তব FY2026 EDGAR ব্যাংক ফাইলিং দেখুন, অথবা পূর্ণ গবেষণা কমিটি ও শক ল্যাব চালান।',
    'journey1.title': '১. আর্থিক দাবি যাচাই করুন',
    'journey1.desc': 'ICICI Bank ও HDFC Bank-এর যাচাইকৃত FY2026 ফাইলিং বা সিন্থেটিক ডেটার বিপরীতে যেকোনো আর্থিক দাবি পরীক্ষা করুন।',
    'journey1.cta': 'নিচে দাবি যাচাই করুন',
    'journey2.title': '২. বাস্তব EDGAR ব্যাংক প্রমাণ দেখুন',
    'journey2.desc': 'সঠিক টেবিল/সারি লোকেটর ও অযাচাইকৃত তথ্যের স্পষ্ট বিজ্ঞপ্তিসহ ICICI Bank (Indian GAAP) ও HDFC Bank (U.S. GAAP) Form 20-F তথ্য দেখুন।',
    'journey2.cta': 'ফাইলিং এক্সপ্লোরার খুলুন',
    'journey3.title': '৩. গবেষণা, ক্যালিব্রেশন ও শক ল্যাব',
    'journey3.desc': 'নিয়তান্ত্রিক পূর্বাভাস, ওয়াক-ফরওয়ার্ড ক্যালিব্রেশন, 100,000 INR পেপার পোর্টফোলিও এবং নিয়ন্ত্রিত মার্কেট শক রিপ্লে চালান।',
    'journey3.cta': 'কর্মক্ষেত্র ও ল্যাব দেখুন',
    'claim.title': 'ক্লেম-ফার্স্ট ভেরিফায়ার (দাবি যাচাই)',
    'claim.subtitle': 'দাবিগুলো নিয়তান্ত্রিক বা সিন্থেটিক-অনলি লাইভ AI দিয়ে যাচাই করুন। প্রমাণ না থাকলে ফলাফল Unverified হয়, Contradicted নয়।',
    'claim.input_label': 'যাচাই করার জন্য আর্থিক দাবি (3–2,000 অক্ষর)',
    'claim.company_label': 'কোম্পানি ফিল্টার (ঐচ্ছিক)',
    'claim.asof_label': 'পয়েন্ট-ইন-টাইম তারিখ (ঐচ্ছিক)',
    'claim.mode_label': 'নির্বাহ মোড',
    'claim.url_label': 'অনুমোদিত উৎস URL (ঐচ্ছিক, https://)',
    'claim.replay_label': 'রিপ্লে যাচাইকরণ ID',
    'claim.fallback_label': 'Gemini ব্যর্থ হলে Groq ফলব্যাক অনুমতি দিন (শুধুমাত্র সিন্থেটিক)',
    'claim.submit': 'দাবি যাচাই করুন',
    'claim.verifying': 'দাবি যাচাই হচ্ছে…',
    'claim.empty_title': 'এখনও কোনো দাবি যাচাই হয়নি',
    'claim.empty_desc': 'উদ্ধৃতি ও উপ-দাবি বিশ্লেষণ দেখতে উপরে একটি আর্থিক দাবি লিখুন বা নমুনা নির্বাচন করুন।',
    'claim.loading': 'স্বীকৃত ফাইলিং এবং ডেটার বিপরীতে দাবি যাচাই করা হচ্ছে…',
    'claim.blocked_alt': 'অনুমোদিত বিকল্প: অফলাইন নিয়তান্ত্রিক মোড বা কাল্পনিক প্রদর্শনী ডেটাতে পরিবর্তন করুন।',
    'claim.unverified_note': 'Unverified মানে কোনো স্বীকৃত উৎস এটি নিশ্চিত বা খণ্ডন করেনি — প্রমাণের অভাব খণ্ডন নয়।',
    'filings.title': 'বাস্তব SEC EDGAR ব্যাংক প্রমাণ (FY2026)',
    'filings.subtitle': 'সঠিক টেবিল/সারি লোকেটরসহ ICICIBANK (Indian GAAP) এবং HDFCBANK (U.S. GAAP)-এর Form 20-F তথ্য।',
    'filings.reload': 'ফাইলিং রিফ্রেশ করুন',
    'filings.loading': 'SEC EDGAR ব্যাংক ফাইলিং লোড হচ্ছে…',
    'filings.empty': 'ICICIBANK এবং HDFCBANK-এর FY2026 মেট্রিক দেখতে EDGAR ফাইলিং খুলুন।',
    'filings.unverified_heading': 'অযাচাইকৃত ও বাদ দেওয়া মেট্রিক বিজ্ঞপ্তি',
    'calibration.title': 'ওয়াক-ফরওয়ার্ড ক্যালিব্রেশন ও সিন্থেটিক পেপার ব্যাকটেস্ট',
    'calibration.badge': 'SYNTHETIC FIXTURE — শুধুমাত্র শিক্ষামূলক গবেষণার জন্য',
    'calibration.loading': 'সিন্থেটিক ক্যালিব্রেশন ও পেপার ব্যাকটেস্ট লোড হচ্ছে…',
    'research.title': 'গবেষণা কর্মক্ষেত্র',
    'tab.claims': 'দাবি যাচাই',
    'tab.filings': 'EDGAR ফাইলিং',
    'tab.overview': 'সারসংক্ষেপ',
    'tab.report': 'গবেষণা প্রতিবেদন',
    'tab.committee': 'AI কমিটি',
    'tab.evidence': 'প্রমাণ কেন্দ্র',
    'tab.portfolio': 'পেপার পোর্টফোলিও',
    'market_lab.title': 'মার্কেট শক ল্যাবরেটরি',
    'methodology.title': 'পদ্ধতি',
    'about.title': 'সম্পর্কে ও স্বচ্ছতা',
    'footer.explore': 'অন্বেষণ',
    'footer.transparency': 'স্বচ্ছতা',
    'footer.tagline': 'বুদ্ধিমত্তা, যাচাইকৃত।',
    'footer.disclaimer': 'শুধুমাত্র শিক্ষামূলক আর্থিক গবেষণা ও পেপার সিমুলেশন। VeriDesk ব্যক্তিগত বিনিয়োগ পরামর্শ বা ব্রোকারেজ সেবা প্রদান করে না।',
    'state.pending': 'অপেক্ষমাণ',
    'state.blocked': 'অধিকার বা নীতি গেট দ্বারা অবরুদ্ধ',
    'state.failed': 'অনুরোধ ব্যর্থ হয়েছে',
  },
};

export function normalizeLang(raw) {
  const code = String(raw || '').trim().toLowerCase();
  return SUPPORTED_LANGS.includes(code) ? code : 'en';
}

export function getLanguage() {
  return currentLang;
}

export function t(key, vars = {}, lang = currentLang) {
  const normLang = normalizeLang(lang);
  const dict = TRANSLATIONS[normLang] || TRANSLATIONS.en;
  let template = dict[key] ?? TRANSLATIONS.en[key] ?? key;
  for (const [varKey, val] of Object.entries(vars || {})) {
    template = template.replaceAll(`{${varKey}}`, val == null ? '' : String(val));
  }
  return template;
}

export function onLanguageChange(fn) {
  if (typeof fn === 'function') listeners.add(fn);
  return () => listeners.delete(fn);
}

function syncInternalLangLinks(lang) {
  if (typeof document === 'undefined' || typeof document.querySelectorAll !== 'function') return;
  const links = document.querySelectorAll('a[href]');
  for (const a of links) {
    const rawHref = a.getAttribute?.('href');
    if (!rawHref || rawHref.startsWith('#') || /^https?:\/\//i.test(rawHref) || /^mailto:/i.test(rawHref)) {
      continue;
    }
    try {
      const base = typeof window !== 'undefined' && window.location?.href ? window.location.href : 'http://localhost/';
      const parsed = new URL(rawHref, base);
      if (parsed.origin !== new URL(base).origin) continue;
      if (lang === 'en') {
        parsed.searchParams.delete('lang');
      } else {
        parsed.searchParams.set('lang', lang);
      }
      const next = `${parsed.pathname.replace(/^\//, '')}${parsed.search}${parsed.hash}`;
      if (a.setAttribute) {
        a.setAttribute('href', next || rawHref);
      } else {
        a.href = next || rawHref;
      }
    } catch {
      // Ignore malformed relative hrefs
    }
  }
}

export function applyTranslationsToDom(lang = currentLang) {
  if (typeof document === 'undefined') return;
  if (document.documentElement?.setAttribute) {
    document.documentElement.setAttribute('lang', lang);
  } else if (document.documentElement) {
    document.documentElement.lang = lang;
  }

  if (typeof document.querySelectorAll === 'function') {
    for (const el of document.querySelectorAll('[data-i18n]')) {
      const key = el.dataset?.i18n || el.getAttribute?.('data-i18n');
      if (!key) continue;
      const translated = t(key, {}, lang);
      if (translated) el.textContent = translated;
    }
    for (const el of document.querySelectorAll('[data-i18n-aria]')) {
      const key = el.dataset?.i18nAria || el.getAttribute?.('data-i18n-aria');
      if (!key) continue;
      el.setAttribute?.('aria-label', t(key, {}, lang));
    }
  }

  const noticeEl = document.getElementById?.('lang-translation-notice');
  if (noticeEl) {
    const noticeText = t('lang.notice', {}, lang);
    noticeEl.hidden = !noticeText;
    noticeEl.textContent = noticeText;
  }

  const selectEl = document.getElementById?.('lang-select');
  if (selectEl && selectEl.value !== lang) {
    selectEl.value = lang;
  }
  const mobileSelectEl = document.getElementById?.('mobile-lang-select');
  if (mobileSelectEl && mobileSelectEl.value !== lang) {
    mobileSelectEl.value = lang;
  }

  syncInternalLangLinks(lang);
}

export function setLanguage(lang, { syncUrl = true } = {}) {
  const next = normalizeLang(lang);
  currentLang = next;

  if (syncUrl && typeof window !== 'undefined' && window.location?.href && window.history?.replaceState) {
    try {
      const url = new URL(window.location.href);
      if (next === 'en') {
        url.searchParams.delete('lang');
      } else {
        url.searchParams.set('lang', next);
      }
      window.history.replaceState({}, '', `${url.pathname}${url.search}${url.hash}`);
    } catch {
      // Ignore invalid URL contexts in unit tests
    }
  }

  applyTranslationsToDom(next);
  for (const fn of listeners) {
    try {
      fn(next);
    } catch {
      // Isolate listener errors
    }
  }
  return next;
}

export function initI18n() {
  let initial = 'en';
  if (typeof window !== 'undefined' && window.location?.search !== undefined) {
    const params = new URLSearchParams(window.location.search);
    if (params.get('lang')) {
      initial = normalizeLang(params.get('lang'));
    }
  }
  if (initial === 'en' && typeof document !== 'undefined' && document.documentElement?.lang) {
    initial = normalizeLang(document.documentElement.lang);
  }

  currentLang = initial;
  applyTranslationsToDom(initial);

  const selectEl = document.getElementById?.('lang-select');
  const mobileSelectEl = document.getElementById?.('mobile-lang-select');
  selectEl?.addEventListener('change', (e) => setLanguage(e.target.value));
  mobileSelectEl?.addEventListener('change', (e) => setLanguage(e.target.value));

  return initial;
}
