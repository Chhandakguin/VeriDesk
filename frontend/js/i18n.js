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
    'home.hero_sub': 'Fact-check market tips, read simple company reports, and see how financial risk works—without hype or guesswork.',
    'home.hero_disclosure': 'For learning only: Real bank facts come from verified SEC EDGAR filings (ICICI Bank & HDFC Bank). Market simulations and AI demos use fictional practice data.',
    'home.cta_guest': 'Try free as Guest',
    'home.cta_tip': 'Check a market tip',
    'home.cta_company': 'Understand a company',
    'home.cta_risk': 'Learn about investment risk',
    'home.cta_workspace': 'Understand a company',
    'home.cta_filings': 'See verified bank filings',
    'home.journeys_heading': 'Three simple ways to get started',
    'home.journeys_lead': 'Start with a market tip you heard, explore real bank facts or fictional practice companies, or see how risk rules protect a portfolio.',
    'journey1.title': '1. Check a market tip',
    'journey1.desc': 'Paste any rumor, WhatsApp tip, or news headline to check if verified FY2026 bank filings or practice data actually support it.',
    'journey1.cta': 'Check a market tip',
    'journey2.title': '2. Understand a company',
    'journey2.desc': 'Compare real FY2026 facts from ICICI Bank (Indian GAAP) and HDFC Bank (U.S. GAAP) alongside safe practice companies—with clear plain-English explanations.',
    'journey2.cta': 'Understand a company',
    'journey3.title': '3. Learn about investment risk',
    'journey3.desc': 'See how past odds, cautious 100,000 INR (₹1 lakh) practice portfolios, and sudden news shocks affect risk limits.',
    'journey3.cta': 'Learn about investment risk',
    'claim.title': 'Check a market tip',
    'claim.subtitle': 'Paste a financial statement below to test it against verified records. When no source exists yet, VeriDesk marks it Unverified—never guessed or treated as false.',
    'claim.input_label': 'What financial tip or claim do you want to check? (3–2,000 characters)',
    'claim.company_search_label': 'Search company by name or ticker',
    'claim.company_label': 'Pick a company (optional)',
    'claim.advanced_summary': 'Advanced options (date cutoff, source URL, test mode)',
    'claim.asof_label': 'Check facts up to date (optional)',
    'claim.mode_label': 'Check mode (advanced)',
    'claim.url_label': 'Allowed source link (optional, https://)',
    'claim.replay_label': 'Re-run previous check ID',
    'claim.fallback_label': 'Allow backup AI model (Groq) if primary (Gemini) fails (fictional data only)',
    'claim.submit': 'Check this tip',
    'claim.verifying': 'Checking verified sources…',
    'claim.empty_title': 'Ready when you are',
    'claim.empty_desc': 'Type a financial tip above or tap a quick example to see whether real evidence supports it.',
    'claim.loading': 'Checking official bank filings and practice data…',
    'claim.blocked_alt': 'Safe option: switch to Offline check or fictional practice company data.',
    'claim.unverified_note': 'Unverified means no approved source confirms or denies this yet — missing evidence is never treated as contradiction.',
    'claim.tech_summary': 'Technical details (check ID, execution mode, and source logs)',
    'filings.title': 'Real Bank Filings (FY2026 · SEC EDGAR)',
    'filings.subtitle': 'Audited Form 20-F numbers for ICICIBANK (Indian GAAP) and HDFCBANK (U.S. GAAP), shown in readable lakh/crore units alongside exact reported figures.',
    'filings.reload': 'Refresh filings',
    'filings.loading': 'Loading verified SEC EDGAR bank filings…',
    'filings.empty': 'Open Verified Filings to see audited FY2026 numbers for ICICIBANK and HDFCBANK.',
    'filings.unverified_heading': 'What VeriDesk Left Out (Not Yet Verified)',
    'calibration.title': 'Past Accuracy Check & Practice Portfolio Test',
    'calibration.badge': 'SYNTHETIC FIXTURE — Educational Practice Data Only',
    'calibration.loading': 'Loading practice accuracy check and portfolio simulation…',
    'research.title': 'Understand a company',
    'tab.claims': 'Check a tip',
    'tab.filings': 'Real bank filings',
    'tab.overview': 'Company summary',
    'tab.report': 'Odds & outlook',
    'tab.committee': 'Analyst views',
    'tab.evidence': 'Source proof',
    'tab.portfolio': 'Risk & practice',
    'market_lab.title': 'Learn about investment risk (News & Shock Lab)',
    'methodology.title': 'How VeriDesk Works (Methodology)',
    'about.title': 'About & Learning Policy',
    'footer.explore': 'Explore',
    'footer.transparency': 'Transparency',
    'footer.tagline': 'Intelligence, verified.',
    'footer.disclaimer': 'Educational financial research and practice simulation only. VeriDesk does not provide personalized investment advice, SEBI-registered recommendations, or brokerage execution.',
    'state.pending': 'In progress',
    'state.blocked': 'Restricted by safety policy',
    'state.failed': 'Could not complete check',
  },
  hi: {
    'lang.label': 'भाषा',
    'lang.notice': 'मशीनी अनुवाद — मालिक द्वारा मानव समीक्षा लंबित। सभी संख्याएँ, INR राशि, प्रतिशत, तिथियाँ और टिकर (ICICIBANK, HDFCBANK, FICT_*) अपरिवर्तित हैं।',
    'nav.research': 'कंपनी समझें',
    'nav.market_lab': 'निवेश जोखिम लैब',
    'nav.methodology': 'यह कैसे काम करता है',
    'nav.about': 'परिचय',
    'nav.open_workspace': 'कंपनी समझें',
    'auth.access_research': 'शोध शुरू करें',
    'auth.session_active': 'सत्र सक्रिय',
    'auth.guest_btn': 'अतिथि के रूप में मुफ्त आज़माएं',
    'auth.passcode_divider': 'या डेमो एक्सेस कोड दर्ज करें',
    'home.hero_sub': 'बाज़ार की टिप्स जांचें, आसान भाषा में कंपनी रिपोर्ट पढ़ें और निवेश जोखिम को बिना किसी भ्रम के समझें।',
    'home.hero_disclosure': 'केवल सीखने के लिए: असली बैंक आँकड़े सत्यापित SEC EDGAR फाइलिंग (ICICI Bank और HDFC Bank) से आते हैं। मार्केट सिमुलेशन और AI डेमो काल्पनिक अभ्यास डेटा का उपयोग करते हैं।',
    'home.cta_guest': 'अतिथि के रूप में मुफ्त शुरू करें',
    'home.cta_tip': 'बाज़ार टिप जांचें',
    'home.cta_company': 'कंपनी को समझें',
    'home.cta_risk': 'निवेश जोखिम सीखें',
    'home.cta_workspace': 'कंपनी को समझें',
    'home.cta_filings': 'सत्यापित बैंक फाइलिंग देखें',
    'home.journeys_heading': 'शुरुआत करने के तीन आसान तरीके',
    'home.journeys_lead': 'सुनी हुई किसी बाज़ार टिप की जांच करें, असली बैंक आँकड़ों या काल्पनिक अभ्यास कंपनियों को समझें, या देखें कि जोखिम नियम पोर्टफोलियो की सुरक्षा कैसे करते हैं।',
    'journey1.title': '1. बाज़ार टिप की जांच करें',
    'journey1.desc': 'कोई भी अफ़वाह, मैसेज या समाचार लिखकर जांचें कि सत्यापित FY2026 बैंक फाइलिंग या अभ्यास डेटा उसका समर्थन करते हैं या नहीं।',
    'journey1.cta': 'बाज़ार टिप जांचें',
    'journey2.title': '2. किसी कंपनी को समझें',
    'journey2.desc': 'ICICI Bank (Indian GAAP) और HDFC Bank (U.S. GAAP) के असली FY2026 आँकड़ों और काल्पनिक अभ्यास कंपनियों को सरल भाषा में समझें।',
    'journey2.cta': 'कंपनी को समझें',
    'journey3.title': '3. निवेश जोखिम को समझें',
    'journey3.desc': 'देखें कि पिछले अनुमान, 100,000 INR (₹1 लाख) अभ्यास पोर्टफोलियो और अचानक आने वाली खबरें जोखिम सीमाओं को कैसे प्रभावित करती हैं।',
    'journey3.cta': 'निवेश जोखिम सीखें',
    'claim.title': 'बाज़ार टिप की जांच करें',
    'claim.subtitle': 'सत्यापित स्रोतों से जांचने के लिए नीचे कोई वित्तीय टिप लिखें। प्रमाण न मिलने पर परिणाम Unverified होता है, इसे गलत नहीं माना जाता।',
    'claim.input_label': 'आप किस वित्तीय टिप या दावे की जांच करना चाहते हैं? (3–2,000 अक्षर)',
    'claim.company_search_label': 'नाम या टिकर से कंपनी खोजें',
    'claim.company_label': 'कंपनी चुनें (वैकल्पिक)',
    'claim.advanced_summary': 'उन्नत विकल्प (तिथि सीमा, स्रोत लिंक, जांच मोड)',
    'claim.asof_label': 'इस तिथि तक के आँकड़े जांचें (वैकल्पिक)',
    'claim.mode_label': 'जांच मोड (उन्नत)',
    'claim.url_label': 'अनुमत स्रोत लिंक (वैकल्पिक, https://)',
    'claim.replay_label': 'पिछला जांच ID दोहराएं',
    'claim.fallback_label': 'Gemini विफल होने पर Groq बैकअप अनुमति दें (केवल काल्पनिक डेटा)',
    'claim.submit': 'यह टिप जांचें',
    'claim.verifying': 'सत्यापित स्रोत जांचे जा रहे हैं…',
    'claim.empty_title': 'जांच के लिए तैयार',
    'claim.empty_desc': 'ऊपर कोई वित्तीय टिप लिखें या नीचे दिया नमूना चुनकर देखें कि क्या प्रमाण इसका समर्थन करते हैं।',
    'claim.loading': 'आधिकारिक बैंक फाइलिंग और अभ्यास डेटा से मिलान किया जा रहा है…',
    'claim.blocked_alt': 'सुरक्षित विकल्प: ऑफलाइन जांच या काल्पनिक अभ्यास डेटा पर स्विच करें।',
    'claim.unverified_note': 'Unverified का अर्थ है कि अभी कोई स्वीकृत स्रोत इसकी पुष्टि या खंडन नहीं करता — प्रमाण न मिलना खंडन नहीं है।',
    'claim.tech_summary': 'तकनीकी विवरण (जांच ID, मोड और स्रोत लॉग)',
    'filings.title': 'वास्तविक बैंक फाइलिंग (FY2026 · SEC EDGAR)',
    'filings.subtitle': 'ICICIBANK (Indian GAAP) और HDFCBANK (U.S. GAAP) के Form 20-F आँकड़े आसान लाख/करोड़ और सटीक मान में।',
    'filings.reload': 'फाइलिंग रीफ्रेश करें',
    'filings.loading': 'SEC EDGAR बैंक फाइलिंग लोड हो रही हैं…',
    'filings.empty': 'ICICIBANK और HDFCBANK के FY2026 आंकड़े देखने के लिए वास्तविक बैंक फाइलिंग खोलें।',
    'filings.unverified_heading': 'असत्यापित आँकड़ों की सूचना',
    'calibration.title': 'पिछली सटीकता जांच और अभ्यास पोर्टफोलियो परीक्षण',
    'calibration.badge': 'SYNTHETIC FIXTURE — केवल शैक्षिक अभ्यास हेतु',
    'calibration.loading': 'अभ्यास सटीकता और पोर्टफोलियो सिमुलेशन लोड हो रहा है…',
    'research.title': 'कंपनी को समझें',
    'tab.claims': 'टिप जांचें',
    'tab.filings': 'असली बैंक फाइलिंग',
    'tab.overview': 'कंपनी सारांश',
    'tab.report': 'संभावना और रिपोर्ट',
    'tab.committee': 'विश्लेषक राय',
    'tab.evidence': 'स्रोत प्रमाण',
    'tab.portfolio': 'जोखिम और अभ्यास',
    'market_lab.title': 'निवेश जोखिम सीखें (समाचार और शॉक लैब)',
    'methodology.title': 'VeriDesk कैसे काम करता है',
    'about.title': 'परिचय और सीखने की नीति',
    'footer.explore': 'अन्वेषण करें',
    'footer.transparency': 'पारदर्शिता',
    'footer.tagline': 'बुद्धिमत्ता, सत्यापित।',
    'footer.disclaimer': 'केवल शैक्षिक वित्तीय शोध और अभ्यास सिमुलेशन। VeriDesk व्यक्तिगत निवेश सलाह या ब्रोकरेज सेवा प्रदान नहीं करता।',
    'state.pending': 'प्रगति पर',
    'state.blocked': 'सुरक्षा नीति द्वारा प्रतिबंधित',
    'state.failed': 'जांच पूरी नहीं हो सकी',
  },
  bn: {
    'lang.label': 'ভাষা',
    'lang.notice': 'মেশিন-অনূদিত — মালিকের মানবিক পর্যালোচনা বাকি। সমস্ত সংখ্যা, INR পরিমাণ, শতাংশ, তারিখ এবং টিকার (ICICIBANK, HDFCBANK, FICT_*) অপরিবর্তিত রয়েছে।',
    'nav.research': 'কোম্পানি বুঝুন',
    'nav.market_lab': 'ঝুঁকি ল্যাব',
    'nav.methodology': 'কীভাবে কাজ করে',
    'nav.about': 'সম্পর্কে',
    'nav.open_workspace': 'কোম্পানি বুঝুন',
    'auth.access_research': 'গবেষণা শুরু করুন',
    'auth.session_active': 'সেশন সক্রিয়',
    'auth.guest_btn': 'অতিথি হিসেবে বিনামূল্যে চেষ্টা করুন',
    'auth.passcode_divider': 'অথবা ডেমো অ্যাক্সেস কোড দিন',
    'home.hero_sub': 'বাজারের টিপ যাচাই করুন, সহজ ভাষায় কোম্পানির রিপোর্ট পড়ুন এবং অহেতুক জটিলতা ছাড়াই বিনিয়োগের ঝুঁকি বুঝুন।',
    'home.hero_disclosure': 'শুধুমাত্র শেখার জন্য: বাস্তব ব্যাংকের তথ্য যাচাইকৃত SEC EDGAR ফাইলিং (ICICI Bank ও HDFC Bank) থেকে নেওয়া। মার্কেট সিমুলেশন ও AI ডেমো কাল্পনিক অনুশীলন ডেটা ব্যবহার করে।',
    'home.cta_guest': 'অতিথি হিসেবে শুরু করুন',
    'home.cta_tip': 'বাজারের টিপ যাচাই করুন',
    'home.cta_company': 'কোম্পানি বুঝুন',
    'home.cta_risk': 'বিনিয়োগের ঝুঁকি জানুন',
    'home.cta_workspace': 'কোম্পানি বুঝুন',
    'home.cta_filings': 'যাচাইকৃত ব্যাংক ফাইলিং দেখুন',
    'home.journeys_heading': 'শুরু করার তিনটি সহজ উপায়',
    'home.journeys_lead': 'শোনা কোনো বাজারের টিপ যাচাই করুন, বাস্তব ব্যাংক তথ্য বা কাল্পনিক অনুশীলন কোম্পানি দেখুন, অথবা ঝুঁকির নিয়ম কীভাবে পোর্টফোলিও রক্ষা করে তা জানুন।',
    'journey1.title': '১. বাজারের টিপ যাচাই করুন',
    'journey1.desc': 'যেকোনো গুজব, মেসেজ বা খবর লিখে দেখুন যাচাইকৃত FY2026 ব্যাংক ফাইলিং বা অনুশীলন ডেটা তা সমর্থন করে কি না।',
    'journey1.cta': 'বাজারের টিপ যাচাই করুন',
    'journey2.title': '২. একটি কোম্পানিকে বুঝুন',
    'journey2.desc': 'ICICI Bank (Indian GAAP) এবং HDFC Bank (U.S. GAAP)-এর বাস্তব FY2026 তথ্য এবং কাল্পনিক অনুশীলন কোম্পানি সহজ ভাষায় বুঝুন।',
    'journey2.cta': 'কোম্পানি বুঝুন',
    'journey3.title': '৩. বিনিয়োগের ঝুঁকি সম্পর্কে জানুন',
    'journey3.desc': 'অতীতের সম্ভাবনা, সতর্ক 100,000 INR (₹১ লাখ) অনুশীলন পোর্টফোলিও এবং হঠাৎ খবরের ধাক্কা কীভাবে ঝুঁকির সীমায় প্রভাব ফেলে তা দেখুন।',
    'journey3.cta': 'বিনিয়োগের ঝুঁকি জানুন',
    'claim.title': 'বাজারের টিপ যাচাই করুন',
    'claim.subtitle': 'যাচাইকৃত তথ্যের বিপরীতে পরীক্ষা করতে নিচে কোনো আর্থিক দাবি লিখুন। প্রমাণ না থাকলে ফলাফল Unverified হয়—ভুল বলে ধরে নেওয়া হয় না।',
    'claim.input_label': 'কোন আর্থিক টিপ বা দাবি যাচাই করতে চান? (3–2,000 অক্ষর)',
    'claim.company_search_label': 'নাম বা টিকার দিয়ে কোম্পানি খুঁজুন',
    'claim.company_label': 'কোম্পানি বাছুন (ঐচ্ছিক)',
    'claim.advanced_summary': 'উন্নত বিকল্প (তারিখ সীমা, উৎস লিংক, যাচাই মোড)',
    'claim.asof_label': 'এই তারিখ পর্যন্ত তথ্য দেখুন (ঐচ্ছিক)',
    'claim.mode_label': 'যাচাই মোড (উন্নত)',
    'claim.url_label': 'অনুমোদিত উৎস লিংক (ঐচ্ছিক, https://)',
    'claim.replay_label': 'আগের যাচাই ID পুনরায় চালান',
    'claim.fallback_label': 'Gemini ব্যর্থ হলে Groq ব্যাকআপ অনুমতি দিন (শুধুমাত্র কাল্পনিক ডেটা)',
    'claim.submit': 'টিপটি যাচাই করুন',
    'claim.verifying': 'যাচাইকৃত উৎস পরীক্ষা করা হচ্ছে…',
    'claim.empty_title': 'শুরু করার জন্য প্রস্তুত',
    'claim.empty_desc': 'উপরে একটি আর্থিক টিপ লিখুন বা নিচের উদাহরণে ট্যাপ করে দেখুন প্রমাণ এটি সমর্থন করে কি না।',
    'claim.loading': 'অফিসিয়াল ব্যাংক ফাইলিং এবং অনুশীলন ডেটার সাথে মিলিয়ে দেখা হচ্ছে…',
    'claim.blocked_alt': 'নিরাপদ বিকল্প: অফলাইন যাচাই বা কাল্পনিক অনুশীলন ডেটাতে পরিবর্তন করুন।',
    'claim.unverified_note': 'Unverified মানে এখনও কোনো অনুমোদিত উৎস এটি নিশ্চিত বা খণ্ডন করেনি — প্রমাণের অভাব খণ্ডন নয়।',
    'claim.tech_summary': 'প্রযুক্তিগত বিবরণ (যাচাই ID, মোড ও উৎস লগ)',
    'filings.title': 'বাস্তব ব্যাংক ফাইলিং (FY2026 · SEC EDGAR)',
    'filings.subtitle': 'ICICIBANK (Indian GAAP) এবং HDFCBANK (U.S. GAAP)-এর Form 20-F তথ্য সহজ লাখ/কোটি ও সঠিক অঙ্কে।',
    'filings.reload': 'ফাইলিং রিফ্রেশ করুন',
    'filings.loading': 'SEC EDGAR ব্যাংক ফাইলিং লোড হচ্ছে…',
    'filings.empty': 'ICICIBANK এবং HDFCBANK-এর FY2026 তথ্য দেখতে বাস্তব ব্যাংক ফাইলিং খুলুন।',
    'filings.unverified_heading': 'অযাচাইকৃত তথ্যের বিজ্ঞপ্তি',
    'calibration.title': 'অতীত নির্ভুলতা যাচাই ও অনুশীলন পোর্টফোলিও পরীক্ষা',
    'calibration.badge': 'SYNTHETIC FIXTURE — শুধুমাত্র শিক্ষামূলক অনুশীলনের জন্য',
    'calibration.loading': 'অনুশীলন নির্ভুলতা ও পোর্টফোলিও সিমুলেশন লোড হচ্ছে…',
    'research.title': 'একটি কোম্পানিকে বুঝুন',
    'tab.claims': 'টিপ যাচাই',
    'tab.filings': 'বাস্তব ব্যাংক ফাইলিং',
    'tab.overview': 'কোম্পানি সারসংক্ষেপ',
    'tab.report': 'সম্ভাবনা ও রিপোর্ট',
    'tab.committee': 'বিশ্লেষকদের মতামত',
    'tab.evidence': 'উৎস প্রমাণ',
    'tab.portfolio': 'ঝুঁকি ও অনুশীলন',
    'market_lab.title': 'বিনিয়োগের ঝুঁকি সম্পর্কে জানুন (নিউজ ও শক ল্যাব)',
    'methodology.title': 'VeriDesk কীভাবে কাজ করে',
    'about.title': 'সম্পর্কে ও শেখার নীতিমালা',
    'footer.explore': 'অন্বেষণ',
    'footer.transparency': 'স্বচ্ছতা',
    'footer.tagline': 'বুদ্ধিমত্তা, যাচাইকৃত।',
    'footer.disclaimer': 'শুধুমাত্র শিক্ষামূলক আর্থিক গবেষণা ও অনুশীলন সিমুলেশন। VeriDesk ব্যক্তিগত বিনিয়োগ পরামর্শ বা ব্রোকারেজ সেবা প্রদান করে না।',
    'state.pending': 'অপেক্ষমাণ',
    'state.blocked': 'সুরক্ষা নীতি দ্বারা সীমাবদ্ধ',
    'state.failed': 'যাচাই সম্পন্ন করা যায়নি',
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
