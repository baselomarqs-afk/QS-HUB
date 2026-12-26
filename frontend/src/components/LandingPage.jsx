import { useState, useEffect } from 'react';
import {
  Globe,
  CalendarDays,
  Wallet,
  Star,
  MessageSquare,
  CheckCircle2,
  ArrowRight,
  ArrowLeft,
  PlayCircle,
  Ruler,
  FileSpreadsheet,
  ShieldCheck,
  Upload,
  CheckSquare,
  Layers,
  Sun,
  Moon
} from 'lucide-react';
import logoImg from '../assets/logo.png';
import { PrivacyModal, TermsModal, RefundModal } from './LegalModals';

export default function LandingPage({ isArabic, setIsArabic, isDark, setIsDark, onGetStarted, onOpenReviews }) {
  const [activeModal, setActiveModal] = useState(null);
  const [featuredReviews, setFeaturedReviews] = useState([]);

  useEffect(() => {
    fetch('/api/reviews/public?featured_only=true')
      .then(res => res.json())
      .then(data => {
        if (data.reviews && data.reviews.length > 0) {
          setFeaturedReviews(data.reviews);
        }
      })
      .catch(() => {});
  }, []);

  const previewRows = [
    {
      code: 'B.1',
      item: isArabic ? 'خرسانة القواعد والأساسات' : 'Substructure Concrete (C40)',
      qty: '118.40',
      unit: 'm³',
      rate: '395',
      total: '46,768'
    },
    {
      code: 'E.2',
      item: isArabic ? 'مباني طابوق مفرغ 200 مم' : '200mm Hollow Blockwork',
      qty: '1,240.00',
      unit: 'm²',
      rate: '88',
      total: '109,120'
    },
    {
      code: 'F.1',
      item: isArabic ? 'أعمال المحارة الداخلية والخارجية' : 'Internal & External Plastering',
      qty: '2,680.00',
      unit: 'm²',
      rate: '42',
      total: '112,560'
    },
    {
      code: 'F.4',
      item: isArabic ? 'أرضيات بورسلان ورخام' : 'Porcelain & Marble Flooring',
      qty: '582.50',
      unit: 'm²',
      rate: '185',
      total: '107,763'
    }
  ];

  const workflowSteps = [
    {
      num: '01',
      icon: Upload,
      title: isArabic ? 'رفع المخططات الهندسية' : 'Upload Drawings',
      desc: isArabic
        ? 'ارفع ملفات PDF الإنشائية والمعمارية لتصنيف اللوحات والجداول تلقائياً.'
        : 'Upload structural & architectural PDFs for automatic sheet and schedule classification.'
    },
    {
      num: '02',
      icon: CheckSquare,
      title: isArabic ? 'مراجعة المقاسات المستخرجة' : 'Verify Extracted Dimensions',
      desc: isArabic
        ? 'دقّق الأبعاد والجداول بشفافية كاملة مع تنبيه لأي بند مفقود قبل الحساب.'
        : 'Inspect extracted dimensions and schedules transparently with flags on missing items.'
    },
    {
      num: '03',
      icon: FileSpreadsheet,
      title: isArabic ? 'تصدير جدول BOQ بمعادلات حيّة' : 'Export Formula-Linked Excel BOQ',
      desc: isArabic
        ? 'صدّر ملف Excel احترافي مرتبط بورقة Calculation Backup جاهز للتسعير والتقديم.'
        : 'Download a structured Excel BOQ linked to a live Calculation Backup sheet.'
    }
  ];

  const coreModules = [
    {
      num: '01',
      tag: isArabic ? 'حصر الكميات · QTO' : 'MODULE 01 · QTO',
      accent: 'var(--primary)',
      icon: Ruler,
      title: isArabic ? 'حصر الكميات الهندسي (QTO)' : 'Quantity Takeoff (QTO)',
      desc: isArabic
        ? 'قراءة المخططات الإنشائية والمعمارية لاستخراج القواعد والأعمدة والبلاطات والمباني والفتحات، وتصدير جدول كميات Excel بمعادلات حيّة.'
        : 'Read structural and architectural drawings to extract foundations, columns, slabs, blockwork, and openings into live-formula Excel BOQs.',
      meta: isArabic ? 'معيار NRM2 / POMI · ورقة حسابات مرتبطة' : 'NRM2 / POMI · Calculation Backup Sheet'
    },
    {
      num: '02',
      tag: isArabic ? 'الجدول الزمني · CPM' : 'MODULE 02 · CPM',
      accent: 'var(--success)',
      icon: CalendarDays,
      title: isArabic ? 'البرنامج الزمني للأعمال (CPM)' : 'Work Programme (CPM)',
      desc: isArabic
        ? 'بناء الجداول الزمنية ومخططات غانت والمسار الحرج والمراحل الرئيسية لمشاريع الفلل السكنية مع التصدير الفوري.'
        : 'Build Critical Path schedules, Gantt charts, and milestone timelines tailored for UAE residential villa construction.',
      meta: isArabic ? 'مسار حرج · مخطط غانت · تصدير Excel' : 'Critical Path · Gantt Chart · Excel Export'
    },
    {
      num: '03',
      tag: isArabic ? 'التخطيط المالي · S-CURVE' : 'MODULE 03 · FINANCE',
      accent: 'var(--accent)',
      icon: Wallet,
      title: isArabic ? 'التدفق النقدي ومنحنى S-Curve' : 'Cash Flow & S-Curve',
      desc: isArabic
        ? 'تخطيط التدفقات النقدية الشهرية، جداول الدفعات، الاستقطاعات، ومنحنيات السحب المالي طوال مدة تنفيذ المشروع.'
        : 'Forecast monthly cash inflows/outflows, payment schedules, retention, and financial S-curves across project duration.',
      meta: isArabic ? 'جدول دفعات شهري · منحنى S-Curve' : 'Monthly Valuation · S-Curve Forecast'
    }
  ];

  const pricingTiers = [
    {
      code: 'FREE',
      price: isArabic ? 'مجاناً' : '0 AED',
      strike: null,
      period: isArabic ? 'مشروعك الأول لكل أداة' : '1st project per tool',
      quota: isArabic ? 'مشروع واحد مجاني' : '1 Free Project',
      badge: isArabic ? 'ابدأ مجاناً' : 'Starter Trial',
      promo: null,
      highlight: false
    },
    {
      code: 'TIER 1',
      price: '60 AED',
      strike: '120 AED',
      period: isArabic ? 'شهرياً' : 'per month',
      quota: isArabic ? '3 مشاريع شهرياً' : '3 Projects / month',
      badge: isArabic ? 'الأكثر اختياراً' : 'Recommended',
      promo: isArabic ? 'خصم 50% لأول شهر — كود: QTO2026' : '50% off 1st month — Code: QTO2026',
      highlight: true
    },
    {
      code: 'TIER 2',
      price: '125 AED',
      strike: '250 AED',
      period: isArabic ? 'شهرياً' : 'per month',
      quota: isArabic ? '8 مشاريع شهرياً' : '8 Projects / month',
      badge: null,
      promo: isArabic ? 'خصم 50% لأول شهر — كود: QTO2026' : '50% off 1st month — Code: QTO2026',
      highlight: false
    },
    {
      code: 'TIER 3',
      price: '500 AED',
      strike: null,
      period: isArabic ? 'شهرياً' : 'per month',
      quota: isArabic ? '20 مشروع شهرياً' : '20 Projects / month',
      badge: null,
      promo: null,
      highlight: false
    }
  ];

  const defaultReviews = [
    {
      id: 1,
      user_name: 'Eng. Tariq Al-Mansoor',
      user_role: 'Senior Quantity Surveyor',
      company: 'Dubai',
      rating: 5,
      review_title: 'Saved 3 days of manual takeoff',
      review_text: 'أداة عملية لحصر كميات الخرسانة والمباني والتشطيبات بدقة واضحة ومقارنتها بأسعار السوق الإماراتي. تصدير BOQ Excel منسق وجاهز للمراجعة المباشرة.'
    },
    {
      id: 2,
      user_name: 'Eng. Sarah Khalil',
      user_role: 'Commercial Manager',
      company: 'Abu Dhabi',
      rating: 5,
      review_title: 'Structured outputs for villa tenders',
      review_text: 'Having quantity takeoff, CPM work programme, and cash flow S-curves in one disciplined workspace saves hours during UAE residential tender prep.'
    },
    {
      id: 3,
      user_name: 'Eng. Mohammed Al-Hashimi',
      user_role: 'Project Director',
      company: 'Sharjah',
      rating: 5,
      review_title: 'دقة قراءة المخططات والـ Schedules',
      review_text: 'متوافق مع مخططات بلديات دبي والشارقة وعجمان. استخراج جداول القواعد والميدات والأعمدة واضح وقابل للتعديل والتحقق في كل خطوة.'
    }
  ];

  const reviewsToRender = featuredReviews.length > 0 ? featuredReviews.slice(0, 3) : defaultReviews;
  const StepArrow = isArabic ? ArrowLeft : ArrowRight;

  return (
    <div style={{
      minHeight: '100vh',
      backgroundColor: 'var(--bg-primary)',
      color: 'var(--text-primary)',
      fontFamily: 'var(--font-main)',
      direction: isArabic ? 'rtl' : 'ltr',
      textAlign: isArabic ? 'right' : 'left',
      display: 'flex',
      flexDirection: 'column'
    }}>
      {/* Top Navigation Bar */}
      <header style={{
        width: '100%',
        borderBottom: '1px solid var(--border-color)',
        backgroundColor: 'var(--bg-secondary)',
        position: 'sticky',
        top: 0,
        zIndex: 40
      }}>
        <div style={{
          maxWidth: '1160px',
          margin: '0 auto',
          padding: '13px 24px',
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'center',
          flexWrap: 'wrap',
          gap: '12px'
        }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
            <img
              src={logoImg}
              alt="THE QS HUB"
              style={{
                width: '34px',
                height: '34px',
                borderRadius: '6px',
                objectFit: 'cover',
                border: '1px solid var(--border-color)'
              }}
            />
            <div>
              <div style={{ fontWeight: 700, fontSize: '0.98rem', letterSpacing: '-0.02em', lineHeight: 1.1 }}>THE QS HUB</div>
              <div style={{ fontSize: '0.7rem', color: 'var(--text-muted)', fontFamily: 'var(--font-mono)' }}>UAE VILLA QS SUITE</div>
            </div>
          </div>

          <div style={{ display: 'flex', gap: '8px', alignItems: 'center', flexWrap: 'wrap' }}>
            {onOpenReviews && (
              <button
                className="btn btn-secondary"
                onClick={() => onOpenReviews('reviews')}
                style={{ padding: '7px 12px', fontSize: '0.82rem' }}
              >
                <Star size={14} style={{ color: 'var(--accent)' }} />
                {isArabic ? 'المراجعات والدعم' : 'Reviews & Support'}
              </button>
            )}
            {setIsDark && (
              <button
                className="btn btn-secondary"
                onClick={() => setIsDark(!isDark)}
                style={{ padding: '7px 10px', fontSize: '0.82rem' }}
                title={isDark ? (isArabic ? 'التبديل إلى الوضع الفاتح' : 'Switch to Light Mode') : (isArabic ? 'التبديل إلى الوضع الداكن' : 'Switch to Dark Mode')}
                aria-label={isDark ? 'Switch to Light Mode' : 'Switch to Dark Mode'}
              >
                {isDark ? <Sun size={14} /> : <Moon size={14} />}
              </button>
            )}
            <button
              className="btn btn-secondary"
              onClick={() => setIsArabic(!isArabic)}
              style={{ padding: '7px 12px', fontSize: '0.82rem' }}
            >
              <Globe size={14} />
              {isArabic ? 'English' : 'العربية'}
            </button>
            <button className="btn btn-primary" onClick={onGetStarted} style={{ padding: '7px 16px', fontSize: '0.84rem' }}>
              {isArabic ? 'تسجيل الدخول' : 'Sign In'}
            </button>
          </div>
        </div>
      </header>

      {/* Architectural Blueprint Hero (2-Column Split) */}
      <section className="landing-hero-surface landing-hero">
        <div style={{ maxWidth: '1160px', margin: '0 auto', padding: '56px 24px 60px' }}>
          <div className="landing-hero-split">
            {/* Left Column: Typography, CTAs, Trust Specs */}
            <div>
              <div className="eyebrow-label" style={{ marginBottom: '16px' }}>
                <span style={{ width: '6px', height: '6px', borderRadius: '50%', backgroundColor: 'var(--primary)', display: 'inline-block' }} />
                {isArabic ? 'منصة حصر الكميات الهندسية — الإمارات' : 'QUANTITY SURVEYING WORKSPACE · UAE RESIDENTIAL VILLAS'}
              </div>

              <h1 style={{
                fontSize: '2.6rem',
                fontWeight: 700,
                lineHeight: 1.15,
                letterSpacing: '-0.03em',
                marginBottom: '16px',
                color: 'var(--text-primary)'
              }}>
                {isArabic
                  ? 'حصر الكميات، البرنامج الزمني، والتدفق النقدي لمشاريع الفلل بدقة هندسية منظّمة.'
                  : 'Quantity takeoff, CPM work programmes, and cash flow built for UAE villa engineers.'}
              </h1>

              <p style={{
                color: 'var(--text-secondary)',
                fontSize: '1.02rem',
                lineHeight: 1.65,
                marginBottom: '26px',
                maxWidth: '540px'
              }}>
                {isArabic
                  ? 'من مهندسي حصر الكميات إلى مهندسي حصر الكميات. ارفع مخططات الفيلا الإنشائية والمعمارية، راجع المقاسات المستخرجة بشفافية، وصدّر جدول كميات Excel بمعادلات حسابية قابلة للتدقيق.'
                  : 'Built by quantity surveyors, for quantity surveyors. Upload structural and architectural villa drawings, verify extracted dimensions transparently, and export live-formula Excel BOQs.'}
              </p>

              <div style={{ display: 'flex', alignItems: 'center', gap: '10px', flexWrap: 'wrap', marginBottom: '30px' }}>
                <button className="btn btn-primary" onClick={onGetStarted} style={{ padding: '11px 22px', fontSize: '0.92rem' }}>
                  {isArabic ? 'ابدأ مشروعك الأول مجاناً' : 'Start First Project Free'}
                  {isArabic ? <ArrowLeft size={16} /> : <ArrowRight size={16} />}
                </button>
                <a
                  href="#platform-walkthrough"
                  className="btn btn-secondary"
                  style={{ padding: '11px 18px', fontSize: '0.9rem' }}
                >
                  <PlayCircle size={16} />
                  {isArabic ? 'شاهد الجولة العملية' : 'Watch Walkthrough'}
                </a>
              </div>

              {/* 3 Technical Trust Indicators */}
              <div style={{
                display: 'grid',
                gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))',
                gap: '12px',
                paddingTop: '20px',
                borderTop: '1px solid var(--border-color)'
              }}>
                {[
                  { icon: FileSpreadsheet, label: isArabic ? 'معادلات Excel حيّة' : 'Live Excel Formulas', sub: isArabic ? 'ورقة Calculation Backup مرتبطة' : 'Linked Calculation Backup' },
                  { icon: ShieldCheck, label: isArabic ? 'معايير بلديات الإمارات' : 'UAE Municipality Ready', sub: isArabic ? 'هيكل NRM2 / POMI للفلل' : 'NRM2 / POMI villa structure' },
                  { icon: Ruler, label: isArabic ? 'تحقق شفاف قبل الحساب' : 'Transparent Verification', sub: isArabic ? 'تدقيق وتعديل قبل التصدير' : 'Inspect & edit every item' }
                ].map((spec, idx) => {
                  const Icon = spec.icon;
                  return (
                    <div key={idx} style={{ display: 'flex', alignItems: 'flex-start', gap: '8px' }}>
                      <Icon size={15} style={{ color: 'var(--primary)', marginTop: '3px', flexShrink: 0 }} />
                      <div>
                        <div style={{ fontSize: '0.82rem', fontWeight: 600, color: 'var(--text-primary)' }}>{spec.label}</div>
                        <div style={{ fontSize: '0.74rem', color: 'var(--text-muted)' }}>{spec.sub}</div>
                      </div>
                    </div>
                  );
                })}
              </div>
            </div>

            {/* Right Column: Realistic UAE Villa QTO Product Preview Frame */}
            <div style={{
              backgroundColor: 'var(--bg-secondary)',
              border: '1px solid var(--border-strong)',
              borderRadius: '8px',
              boxShadow: 'var(--shadow-lg)',
              overflow: 'hidden'
            }}>
              {/* Preview Window Bar */}
              <div style={{
                padding: '10px 14px',
                backgroundColor: 'var(--bg-elevated)',
                borderBottom: '1px solid var(--border-color)',
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'space-between',
                gap: '10px',
                flexWrap: 'wrap'
              }}>
                <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                  <span style={{ display: 'inline-flex', gap: '5px', alignItems: 'center' }} aria-hidden="true">
                    <span style={{ width: '8px', height: '8px', borderRadius: '50%', backgroundColor: 'var(--border-strong)' }} />
                    <span style={{ width: '8px', height: '8px', borderRadius: '50%', backgroundColor: 'var(--border-strong)' }} />
                    <span style={{ width: '8px', height: '8px', borderRadius: '50%', backgroundColor: 'var(--border-strong)' }} />
                  </span>
                  <span className="mono" style={{ fontSize: '0.73rem', fontWeight: 600, color: 'var(--text-primary)' }}>
                    Villa_G1_Dubai_BOQ.xlsx
                  </span>
                </div>
                <span className="status-pill" style={{
                  fontSize: '0.68rem',
                  padding: '2px 8px',
                  color: 'var(--success)',
                  borderColor: 'rgba(21, 128, 61, 0.35)',
                  backgroundColor: 'var(--success-glow)'
                }}>
                  <CheckCircle2 size={11} />
                  {isArabic ? 'جاهز للتصدير' : 'Export Ready'}
                </span>
              </div>

              {/* Drawing Verification Metadata Strip */}
              <div style={{
                padding: '10px 14px',
                borderBottom: '1px solid var(--border-color)',
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'space-between',
                flexWrap: 'wrap',
                gap: '8px',
                backgroundColor: 'var(--bg-secondary)'
              }}>
                <div style={{ display: 'flex', alignItems: 'center', gap: '7px' }}>
                  <Layers size={14} style={{ color: 'var(--primary)', flexShrink: 0 }} />
                  <span className="mono" style={{ fontSize: '0.74rem', fontWeight: 600, color: 'var(--text-primary)' }}>
                    {isArabic ? 'فيلا G+1 · دبي · تم التحقق من 18 لوحة' : 'G+1 Villa · Dubai · 18 Sheets Verified'}
                  </span>
                </div>
                <span className="mono" style={{
                  fontSize: '0.7rem',
                  color: 'var(--text-muted)',
                  padding: '2px 7px',
                  borderRadius: '4px',
                  backgroundColor: 'var(--bg-elevated)',
                  border: '1px solid var(--border-color)'
                }}>
                  {isArabic ? 'إنشائي + معماري' : 'STR + ARCH'}
                </span>
              </div>

              {/* Excel Formula Bar */}
              <div style={{
                padding: '7px 14px',
                borderBottom: '1px solid var(--border-color)',
                backgroundColor: 'var(--bg-primary)',
                display: 'flex',
                alignItems: 'center',
                gap: '10px',
                direction: 'ltr'
              }}>
                <span className="mono" style={{
                  fontSize: '0.72rem',
                  fontWeight: 600,
                  color: 'var(--primary)',
                  padding: '1px 6px',
                  borderRadius: '3px',
                  border: '1px solid var(--border-color)',
                  backgroundColor: 'var(--bg-secondary)'
                }}>
                  fx
                </span>
                <span className="mono" style={{ fontSize: '0.74rem', color: 'var(--text-secondary)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                  =SUM(E4:E12)
                </span>
                <span className="mono" style={{ marginLeft: 'auto', fontSize: '0.71rem', color: 'var(--text-muted)' }}>
                  BOQ!E13
                </span>
              </div>

              {/* Clean Tabular-Nums BOQ Snippet Table */}
              <div style={{ overflowX: 'auto' }}>
                <table className="hero-preview-table" style={{ fontSize: '0.76rem' }}>
                  <thead>
                    <tr style={{ backgroundColor: 'var(--bg-elevated)', borderBottom: '1px solid var(--border-color)' }}>
                      <th style={{ padding: '8px 10px', textAlign: isArabic ? 'right' : 'left', fontWeight: 600, color: 'var(--text-muted)', fontSize: '0.68rem', textTransform: 'uppercase', letterSpacing: '0.04em' }}>
                        {isArabic ? 'البند' : 'BOQ Item'}
                      </th>
                      <th style={{ padding: '8px 8px', textAlign: 'right', fontWeight: 600, color: 'var(--text-muted)', fontSize: '0.68rem', textTransform: 'uppercase', letterSpacing: '0.04em' }}>
                        {isArabic ? 'الكمية' : 'Qty'}
                      </th>
                      <th style={{ padding: '8px 6px', textAlign: 'center', fontWeight: 600, color: 'var(--text-muted)', fontSize: '0.68rem', textTransform: 'uppercase', letterSpacing: '0.04em' }}>
                        {isArabic ? 'الوحدة' : 'Unit'}
                      </th>
                      <th style={{ padding: '8px 8px', textAlign: 'right', fontWeight: 600, color: 'var(--text-muted)', fontSize: '0.68rem', textTransform: 'uppercase', letterSpacing: '0.04em' }}>
                        {isArabic ? 'الفئة (د.إ)' : 'Rate AED'}
                      </th>
                      <th style={{ padding: '8px 10px', textAlign: 'right', fontWeight: 600, color: 'var(--text-muted)', fontSize: '0.68rem', textTransform: 'uppercase', letterSpacing: '0.04em' }}>
                        {isArabic ? 'الإجمالي' : 'Total AED'}
                      </th>
                    </tr>
                  </thead>
                  <tbody>
                    {previewRows.map((row) => (
                      <tr key={row.code} style={{ borderBottom: '1px solid var(--border-color)' }}>
                        <td style={{ padding: '9px 10px', color: 'var(--text-primary)' }}>
                          <span className="mono" style={{ color: 'var(--primary)', fontWeight: 600, marginInlineEnd: '6px', fontSize: '0.72rem' }}>
                            {row.code}
                          </span>
                          <span style={{ fontWeight: 500 }}>{row.item}</span>
                        </td>
                        <td className="mono" style={{ padding: '9px 8px', textAlign: 'right', color: 'var(--text-primary)', fontWeight: 600 }}>
                          {row.qty}
                        </td>
                        <td className="mono" style={{ padding: '9px 6px', textAlign: 'center', color: 'var(--text-muted)' }}>
                          {row.unit}
                        </td>
                        <td className="mono" style={{ padding: '9px 8px', textAlign: 'right', color: 'var(--text-secondary)' }}>
                          {row.rate}
                        </td>
                        <td className="mono" style={{ padding: '9px 10px', textAlign: 'right', color: 'var(--text-primary)', fontWeight: 600 }}>
                          {row.total}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>

              {/* Preview Footer Totals */}
              <div style={{
                padding: '11px 14px',
                backgroundColor: 'var(--bg-elevated)',
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'space-between',
                gap: '10px',
                flexWrap: 'wrap'
              }}>
                <span style={{ fontSize: '0.73rem', color: 'var(--text-muted)' }}>
                  {isArabic ? 'عينة توضيحية · كل الأرقام مرتبطة بمعادلات' : 'Sample preview · All totals formula-linked'}
                </span>
                <div style={{ display: 'flex', alignItems: 'baseline', gap: '8px' }}>
                  <span style={{ fontSize: '0.72rem', fontWeight: 600, color: 'var(--text-secondary)', textTransform: 'uppercase' }}>
                    {isArabic ? 'الإجمالي الفرعي' : 'Subtotal'}
                  </span>
                  <span className="mono" style={{ fontSize: '0.92rem', fontWeight: 700, color: 'var(--primary)' }}>
                    376,211 AED
                  </span>
                </div>
              </div>
            </div>
          </div>
        </div>
      </section>

      <main style={{ width: '100%', maxWidth: '1160px', margin: '0 auto', padding: '44px 24px 72px', flex: 1 }}>
        {/* Compact Visual 3-Step Workflow Strip */}
        <section style={{ marginBottom: '64px' }}>
          <div style={{
            backgroundColor: 'var(--bg-secondary)',
            border: '1px solid var(--border-color)',
            borderRadius: '8px',
            padding: '20px 22px'
          }}>
            <div style={{
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'space-between',
              flexWrap: 'wrap',
              gap: '8px',
              marginBottom: '16px',
              paddingBottom: '12px',
              borderBottom: '1px solid var(--border-color)'
            }}>
              <span className="eyebrow-label">
                {isArabic ? 'مسار العمل القياسي' : 'STANDARD WORKFLOW'}
              </span>
              <span className="mono" style={{ fontSize: '0.73rem', color: 'var(--text-muted)' }}>
                {isArabic ? 'PDF → مراجعة الأبعاد → Excel BOQ' : 'PDF Drawings → Verified Takeoffs → Formula Excel'}
              </span>
            </div>

            <div className="workflow-strip-grid">
              {workflowSteps.map((step, idx) => {
                const Icon = step.icon;
                return (
                  <div
                    key={step.num}
                    style={{
                      display: 'flex',
                      alignItems: 'flex-start',
                      gap: '12px',
                      padding: '12px 14px',
                      borderRadius: '6px',
                      backgroundColor: 'var(--bg-primary)',
                      border: '1px solid var(--border-color)',
                      position: 'relative'
                    }}
                  >
                    <div style={{
                      width: '32px',
                      height: '32px',
                      borderRadius: '6px',
                      backgroundColor: 'var(--bg-secondary)',
                      border: '1px solid var(--border-strong)',
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'center',
                      color: 'var(--primary)',
                      flexShrink: 0
                    }}>
                      <Icon size={16} />
                    </div>
                    <div style={{ minWidth: 0, flex: 1 }}>
                      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '8px', marginBottom: '4px' }}>
                        <span className="mono" style={{ fontSize: '0.7rem', fontWeight: 600, color: 'var(--primary)' }}>
                          {isArabic ? `الخطوة ${step.num}` : `STEP ${step.num}`}
                        </span>
                        {idx < workflowSteps.length - 1 && (
                          <StepArrow size={13} style={{ color: 'var(--text-muted)', flexShrink: 0 }} />
                        )}
                      </div>
                      <div style={{ fontSize: '0.88rem', fontWeight: 700, color: 'var(--text-primary)', marginBottom: '3px' }}>
                        {step.title}
                      </div>
                      <div style={{ fontSize: '0.78rem', color: 'var(--text-secondary)', lineHeight: 1.5 }}>
                        {step.desc}
                      </div>
                    </div>
                  </div>
                );
              })}
            </div>
          </div>
        </section>

        {/* Core Modules (Structured Architectural Showcase) */}
        <section style={{ marginBottom: '68px' }}>
          <div style={{
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'flex-end',
            flexWrap: 'wrap',
            gap: '12px',
            marginBottom: '24px'
          }}>
            <div>
              <div className="eyebrow-label" style={{ marginBottom: '6px' }}>
                {isArabic ? 'الأدوات الهندسية' : 'CORE MODULES'}
              </div>
              <h2 style={{ fontSize: '1.65rem', fontWeight: 700 }}>
                {isArabic ? 'ثلاث أدوات مستقلة تغطي دورة المشروع الكاملة' : 'Three independent tools covering the commercial lifecycle'}
              </h2>
            </div>
            <span className="mono" style={{ fontSize: '0.74rem', color: 'var(--text-muted)' }}>
              {isArabic ? '3 وحدات مستقلة · بدون تعقيد' : '03 INDEPENDENT MODULES'}
            </span>
          </div>

          <div className="features-grid" style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(300px, 1fr))', gap: '18px' }}>
            {coreModules.map((mod) => {
              const Icon = mod.icon;
              return (
                <div
                  key={mod.num}
                  className="glass-card"
                  style={{
                    display: 'flex',
                    flexDirection: 'column',
                    justifyContent: 'space-between',
                    padding: '24px',
                    gap: '18px',
                    borderTop: `2px solid ${mod.accent}`
                  }}
                >
                  <div>
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '16px', gap: '10px' }}>
                      <span className="status-pill" style={{
                        fontFamily: 'var(--font-mono)',
                        fontSize: '0.68rem',
                        color: 'var(--text-secondary)',
                        borderColor: 'var(--border-strong)',
                        backgroundColor: 'var(--bg-elevated)'
                      }}>
                        {mod.tag}
                      </span>
                      <div style={{
                        width: '36px',
                        height: '36px',
                        borderRadius: '6px',
                        border: '1px solid var(--border-color)',
                        backgroundColor: 'var(--bg-elevated)',
                        display: 'flex',
                        alignItems: 'center',
                        justifyContent: 'center',
                        color: mod.accent,
                        flexShrink: 0
                      }}>
                        <Icon size={18} />
                      </div>
                    </div>
                    <h3 style={{ fontSize: '1.08rem', fontWeight: 700, marginBottom: '8px', color: 'var(--text-primary)' }}>
                      {mod.title}
                    </h3>
                    <p style={{ fontSize: '0.86rem', color: 'var(--text-secondary)', lineHeight: 1.65 }}>
                      {mod.desc}
                    </p>
                  </div>
                  <div style={{
                    paddingTop: '12px',
                    borderTop: '1px solid var(--border-color)',
                    fontSize: '0.74rem',
                    fontFamily: 'var(--font-mono)',
                    color: 'var(--text-muted)',
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'space-between',
                    gap: '8px'
                  }}>
                    <span>{mod.meta}</span>
                    <StepArrow size={13} style={{ color: 'var(--text-muted)', flexShrink: 0 }} />
                  </div>
                </div>
              );
            })}
          </div>
        </section>

        {/* Platform Walkthrough Video (Above Pricing) */}
        <section id="platform-walkthrough" style={{ marginBottom: '68px' }}>
          <div style={{ marginBottom: '22px' }}>
            <div className="eyebrow-label" style={{ marginBottom: '6px' }}>
              {isArabic ? 'عرض عملي مباشر' : 'PLATFORM WALKTHROUGH'}
            </div>
            <h2 style={{ fontSize: '1.65rem', fontWeight: 700, marginBottom: '6px' }}>
              {isArabic ? 'شاهد سير العمل الكامل من رفع اللوحات حتى التصدير' : 'End-to-end workflow from drawing upload to Excel BOQ'}
            </h2>
            <p style={{ color: 'var(--text-secondary)', fontSize: '0.92rem', maxWidth: '640px' }}>
              {isArabic
                ? 'رحلة المهندس الفعلية داخل المنصة: التصنيف، الاستخراج، مراجعة المقاسات، توليد جدول الكميات والجدول الزمني والتدفق النقدي.'
                : 'A direct walkthrough of sheet classification, quantity extraction, dimension verification, BOQ export, scheduling, and cash flow.'}
            </p>
          </div>

          <div className="glass-panel" style={{ overflow: 'hidden' }}>
            <div style={{
              padding: '9px 14px',
              borderBottom: '1px solid var(--border-color)',
              backgroundColor: 'var(--bg-elevated)',
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'space-between',
              fontSize: '0.74rem',
              fontFamily: 'var(--font-mono)',
              color: 'var(--text-muted)'
            }}>
              <span>qshub-demo.mp4</span>
              <span>1080p · HD</span>
            </div>
            <video
              src="/qshub-demo.mp4"
              controls
              autoPlay
              muted
              loop
              playsInline
              preload="metadata"
              style={{
                width: '100%',
                height: 'auto',
                display: 'block',
                backgroundColor: '#090b0e'
              }}
            >
              {isArabic
                ? 'متصفحك لا يدعم تشغيل الفيديو مباشرة.'
                : 'Your browser does not support HTML5 video playback.'}
            </video>
          </div>
        </section>

        {/* Pricing Tiers Section */}
        <section style={{ marginBottom: '68px' }}>
          <div style={{ marginBottom: '26px' }}>
            <div className="eyebrow-label" style={{ marginBottom: '6px' }}>
              {isArabic ? 'الاشتراكات والباقات' : 'PRICING'}
            </div>
            <h2 style={{ fontSize: '1.65rem', fontWeight: 700 }}>
              {isArabic ? 'باقات واضحة بالدرهم الإماراتي لكل أداة' : 'Transparent AED plans per tool'}
            </h2>
          </div>

          <div className="pricing-grid" style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: '16px' }}>
            {pricingTiers.map((tier) => (
              <div
                key={tier.code}
                className="glass-card"
                style={{
                  padding: '22px',
                  display: 'flex',
                  flexDirection: 'column',
                  justifyContent: 'space-between',
                  border: tier.highlight ? '1.5px solid var(--primary)' : '1px solid var(--border-color)',
                  position: 'relative'
                }}
              >
                <div>
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '14px' }}>
                    <span className="mono" style={{ fontSize: '0.75rem', fontWeight: 600, color: tier.highlight ? 'var(--primary)' : 'var(--text-muted)' }}>
                      {tier.code}
                    </span>
                    {tier.badge && (
                      <span className="status-pill" style={{
                        color: tier.highlight ? 'var(--primary)' : 'var(--success)',
                        borderColor: tier.highlight ? 'var(--primary)' : 'var(--border-strong)'
                      }}>
                        {tier.badge}
                      </span>
                    )}
                  </div>

                  <div style={{ minHeight: '20px', fontSize: '0.82rem', color: 'var(--text-muted)', textDecoration: 'line-through', fontFamily: 'var(--font-mono)' }}>
                    {tier.strike || '\u00A0'}
                  </div>
                  <div className="mono" style={{ fontSize: '1.85rem', fontWeight: 700, color: 'var(--text-primary)', lineHeight: 1.15 }}>
                    {tier.price}
                  </div>
                  <div style={{ fontSize: '0.8rem', color: 'var(--text-muted)', marginBottom: '16px', marginTop: '2px' }}>
                    {tier.period}
                  </div>

                  <div style={{ borderTop: '1px solid var(--border-color)', paddingTop: '14px', fontSize: '0.9rem', fontWeight: 600, color: 'var(--text-primary)' }}>
                    {tier.quota}
                  </div>

                  {tier.promo && (
                    <div style={{
                      marginTop: '10px',
                      padding: '6px 9px',
                      borderRadius: '4px',
                      backgroundColor: 'var(--bg-elevated)',
                      border: '1px solid var(--border-color)',
                      fontSize: '0.74rem',
                      color: 'var(--accent)',
                      fontWeight: 600
                    }}>
                      {tier.promo}
                    </div>
                  )}
                </div>

                <button
                  onClick={onGetStarted}
                  className={tier.highlight ? 'btn btn-primary' : 'btn btn-secondary'}
                  style={{ width: '100%', marginTop: '18px', fontSize: '0.84rem' }}
                >
                  {isArabic ? 'ابدأ الآن' : 'Get Started'}
                </button>
              </div>
            ))}
          </div>
        </section>

        {/* Customer Testimonials */}
        <section>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-end', flexWrap: 'wrap', gap: '16px', marginBottom: '26px' }}>
            <div>
              <div className="eyebrow-label" style={{ marginBottom: '6px' }}>
                {isArabic ? 'آراء المهندسين' : 'FIELD FEEDBACK'}
              </div>
              <h2 style={{ fontSize: '1.65rem', fontWeight: 700 }}>
                {isArabic ? 'تقييمات مهندسي حصر الكميات والمقاولات في الإمارات' : 'What UAE estimators & project directors say'}
              </h2>
            </div>
            {onOpenReviews && (
              <button
                onClick={() => onOpenReviews('reviews')}
                className="btn btn-secondary"
                style={{ fontSize: '0.84rem' }}
              >
                <MessageSquare size={15} />
                {isArabic ? 'جميع المراجعات والاستفسارات' : 'All Reviews & Inquiries'}
                {isArabic ? <ArrowLeft size={14} /> : <ArrowRight size={14} />}
              </button>
            )}
          </div>

          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(300px, 1fr))', gap: '18px' }}>
            {reviewsToRender.map(r => (
              <div key={r.id} className="glass-card" style={{
                padding: '22px',
                display: 'flex',
                flexDirection: 'column',
                justifyContent: 'space-between',
                gap: '16px'
              }}>
                <div>
                  <div style={{ display: 'flex', alignItems: 'center', gap: '2px', marginBottom: '12px' }}>
                    {[...Array(r.rating || 5)].map((_, i) => (
                      <Star key={i} size={14} fill="var(--accent)" color="var(--accent)" />
                    ))}
                  </div>
                  {r.review_title && (
                    <h4 style={{ fontSize: '0.96rem', fontWeight: 700, marginBottom: '8px' }}>
                      {r.review_title}
                    </h4>
                  )}
                  <p style={{ fontSize: '0.86rem', color: 'var(--text-secondary)', lineHeight: 1.65 }}>
                    {r.review_text}
                  </p>
                </div>

                <div style={{
                  display: 'flex',
                  alignItems: 'center',
                  gap: '10px',
                  paddingTop: '12px',
                  borderTop: '1px solid var(--border-color)'
                }}>
                  <div style={{
                    width: '32px',
                    height: '32px',
                    borderRadius: '6px',
                    backgroundColor: 'var(--bg-elevated)',
                    border: '1px solid var(--border-strong)',
                    color: 'var(--text-primary)',
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'center',
                    fontWeight: 700,
                    fontSize: '0.8rem',
                    fontFamily: 'var(--font-mono)'
                  }}>
                    {r.user_name ? r.user_name.charAt(0).toUpperCase() : 'E'}
                  </div>
                  <div>
                    <div style={{ fontWeight: 600, fontSize: '0.85rem', color: 'var(--text-primary)', display: 'flex', alignItems: 'center', gap: '5px' }}>
                      {r.user_name}
                      <CheckCircle2 size={13} style={{ color: 'var(--primary)' }} />
                    </div>
                    <div style={{ fontSize: '0.75rem', color: 'var(--text-muted)' }}>
                      {r.user_role}{r.company ? ` · ${r.company}` : ''}
                    </div>
                  </div>
                </div>
              </div>
            ))}
          </div>
        </section>
      </main>

      {/* Footer */}
      <footer style={{
        width: '100%',
        borderTop: '1px solid var(--border-color)',
        backgroundColor: 'var(--bg-secondary)',
        padding: '24px'
      }}>
        <div style={{
          maxWidth: '1160px',
          margin: '0 auto',
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'center',
          flexWrap: 'wrap',
          gap: '14px',
          fontSize: '0.8rem',
          color: 'var(--text-muted)'
        }}>
          <div>© 2026 THE QS HUB · support@qshub.online</div>
          <div style={{ display: 'flex', gap: '18px' }}>
            <button onClick={() => setActiveModal('privacy')} style={{ background: 'transparent', border: 'none', cursor: 'pointer', fontSize: '0.8rem', color: 'var(--text-secondary)' }}>
              {isArabic ? 'سياسة الخصوصية' : 'Privacy Policy'}
            </button>
            <button onClick={() => setActiveModal('terms')} style={{ background: 'transparent', border: 'none', cursor: 'pointer', fontSize: '0.8rem', color: 'var(--text-secondary)' }}>
              {isArabic ? 'شروط الاستخدام' : 'Terms of Use'}
            </button>
            <button onClick={() => setActiveModal('refund')} style={{ background: 'transparent', border: 'none', cursor: 'pointer', fontSize: '0.8rem', color: 'var(--text-secondary)' }}>
              {isArabic ? 'سياسة الاسترداد' : 'Refund Policy'}
            </button>
          </div>
        </div>
      </footer>

      <PrivacyModal isOpen={activeModal === 'privacy'} onClose={() => setActiveModal(null)} isArabic={isArabic} />
      <TermsModal isOpen={activeModal === 'terms'} onClose={() => setActiveModal(null)} isArabic={isArabic} />
      <RefundModal isOpen={activeModal === 'refund'} onClose={() => setActiveModal(null)} isArabic={isArabic} />
    </div>
  );
}
