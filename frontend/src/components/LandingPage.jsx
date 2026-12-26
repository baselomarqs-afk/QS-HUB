import { useState, useEffect } from 'react';
import {
  Zap,
  Globe,
  CalendarDays,
  Wallet,
  Star,
  MessageSquare,
  CheckCircle2,
  ArrowRight,
  ArrowLeft,
  PlayCircle,
  Sun,
  Moon
} from 'lucide-react';
import logoImg from '../assets/logo.png';
import { PrivacyModal, TermsModal, RefundModal } from './LegalModals';

const DEFAULT_REVIEWS = [
  {
    id: 1,
    user_name: 'Eng. Tariq Al-Mansoor',
    user_role: 'Senior Quantity Surveyor',
    company: 'Dubai',
    rating: 5,
    review_title: 'Saved 3 days of manual takeoff',
    review_text: 'أداة استثنائية لحصر كميات الخرسانة والمباني والتشطيبات بدقة عالية ومقارنتها بأسعار السوق الإماراتي. تصدير BOQ Excel منسق جاهز للاستخدام مباشرة.'
  },
  {
    id: 2,
    user_name: 'Eng. Sarah Khalil',
    user_role: 'Commercial Manager',
    company: 'Abu Dhabi',
    rating: 5,
    review_title: 'Seamless integration with Work Programme',
    review_text: 'The automatic derivation of cash flow and Gantt charts from extracted BOQ quantities is a game changer for estimating tenders in the UAE.'
  },
  {
    id: 3,
    user_name: 'Eng. Mohammed Al-Hashimi',
    user_role: 'Project Director',
    company: 'Sharjah',
    rating: 5,
    review_title: 'دقة قراءة المخططات والـ Schedules',
    review_text: 'متوافق تماماً مع مخططات بلديات دبي والشارقة وعجمان. التعرف على جداول القواعد والميدات والأعمدة تم باحترافية عالية جداً.'
  }
];

export default function LandingPage({ isArabic, setIsArabic, isDark, setIsDark, onGetStarted, onOpenReviews }) {
  const [activeModal, setActiveModal] = useState(null);
  const [featuredReviews, setFeaturedReviews] = useState([]);

  useEffect(() => {
    let active = true;
    fetch('/api/reviews/public?featured_only=true')
      .then((res) => res.json())
      .then((data) => {
        if (active && data.reviews?.length > 0) {
          setFeaturedReviews(data.reviews);
        }
      })
      .catch(() => {});
    return () => { active = false; };
  }, []);

  const features = [
    {
      key: 'qto',
      icon: Zap,
      iconFill: '#3b82f6',
      iconColor: '#3b82f6',
      iconBg: 'rgba(59, 130, 246, 0.14)',
      title: isArabic ? 'مساعد حصر الكميات الذكي' : 'Your QS Assistant',
      desc: isArabic
        ? 'وفر الوقت والجهد لإنجاز أكثر من 80% من جداول كميات مشاريع الفلل بمتوسط دقة يصل إلى 80%.'
        : 'Save time and efforts to complete +80% from your villa project BOQ with 80% average accuracy.'
    },
    {
      key: 'programme',
      icon: CalendarDays,
      iconColor: '#10b981',
      iconBg: 'rgba(16, 185, 129, 0.14)',
      title: isArabic ? 'الجدول الزمني' : 'WORK PROGRAMME',
      desc: isArabic
        ? 'توليد جداول زمنية ومخططات غانت والمراحل الرئيسية للمشروع تلقائياً من الكميات المحصورة.'
        : 'Generate work schedules, Gantt charts, and milestones automatically derived from measured quantities.'
    },
    {
      key: 'cashflow',
      icon: Wallet,
      iconColor: '#f59e0b',
      iconBg: 'rgba(245, 158, 11, 0.14)',
      title: isArabic ? 'التدفق النقدي' : 'CASH FLOW',
      desc: isArabic
        ? 'توقع التدفقات النقدية وجداول الدفعات وتوليد منحنيات S-Curve للتخطيط المالي للمشروع.'
        : 'Forecast project cash flows, payment schedules, and generate financial S-curves for budget planning.'
    }
  ];

  const pricingTiers = [
    {
      code: 'FREE',
      price: 'Free',
      priceColor: 'var(--primary)',
      period: isArabic ? 'لكل أداة' : 'per tool',
      quota: isArabic ? 'مشروعك الأول مجاناً' : 'Your 1st project free',
      quotaColor: 'var(--success)',
      ribbon: isArabic ? 'ابدأ مجاناً' : 'Start Free'
    },
    {
      code: 'TIER 1',
      codeColor: 'var(--primary)',
      strike: '120 AED',
      price: '60 AED',
      priceColor: 'var(--success)',
      period: isArabic ? 'لكل شهر' : 'per month',
      quota: isArabic ? '3 مشاريع حصر' : '3 Projects',
      promo: true
    },
    {
      code: 'TIER 2',
      strike: '250 AED',
      price: '125 AED',
      priceColor: 'var(--success)',
      period: isArabic ? 'لكل شهر' : 'per month',
      quota: isArabic ? '8 مشاريع حصر' : '8 Projects',
      promo: true
    },
    {
      code: 'TIER 3',
      price: '500 AED',
      priceColor: 'var(--text-primary)',
      period: isArabic ? 'لكل شهر' : 'per month',
      quota: isArabic ? '20 مشروع حصر' : '20 Projects'
    }
  ];

  const reviewsToRender = featuredReviews.length > 0 ? featuredReviews.slice(0, 3) : DEFAULT_REVIEWS;

  return (
    <div
      className="lp-shell"
      style={{
        direction: isArabic ? 'rtl' : 'ltr',
        textAlign: isArabic ? 'right' : 'left'
      }}
    >
      {/* Navigation Header */}
      <header className="lp-header">
        <div style={{ display: 'flex', alignItems: 'center', gap: '12px' }}>
          <img
            src={logoImg}
            alt="THE QS HUB"
            style={{
              width: '42px',
              height: '42px',
              borderRadius: '50%',
              objectFit: 'cover',
              border: '1.5px solid rgba(59, 130, 246, 0.35)'
            }}
          />
          <h2 style={{ fontFamily: 'var(--font-display)', fontSize: '1.25rem', fontWeight: 800 }}>THE QS HUB</h2>
        </div>

        <div style={{ display: 'flex', gap: '10px', alignItems: 'center', flexWrap: 'wrap' }}>
          {onOpenReviews && (
            <button
              className="btn btn-secondary"
              onClick={() => onOpenReviews('reviews')}
              style={{ padding: '6px 14px', fontSize: '0.85rem', gap: '6px' }}
            >
              <Star size={14} color="#eab308" />
              {isArabic ? 'المراجعات والدعم' : 'Reviews & Support'}
            </button>
          )}
          {setIsDark && (
            <button
              className="btn btn-secondary"
              onClick={() => setIsDark(!isDark)}
              style={{ padding: '6px 10px', fontSize: '0.85rem' }}
              title={isDark ? (isArabic ? 'التبديل إلى الوضع الفاتح' : 'Switch to Light Mode') : (isArabic ? 'التبديل إلى الوضع الداكن' : 'Switch to Dark Mode')}
              aria-label={isDark ? 'Switch to Light Mode' : 'Switch to Dark Mode'}
            >
              {isDark ? <Sun size={14} /> : <Moon size={14} />}
            </button>
          )}
          <button
            className="btn btn-secondary"
            onClick={() => setIsArabic(!isArabic)}
            style={{ padding: '6px 12px', fontSize: '0.85rem', gap: '6px' }}
          >
            <Globe size={14} />
            {isArabic ? 'English' : 'العربية'}
          </button>
          <button className="btn btn-primary" onClick={onGetStarted} style={{ padding: '6px 16px', fontSize: '0.88rem' }}>
            {isArabic ? 'تسجيل الدخول' : 'Sign In'}
          </button>
        </div>
      </header>

      {/* Hero Banner */}
      <section className="glass-panel landing-hero lp-hero">
        <img
          src={logoImg}
          alt="THE QS HUB Logo"
          style={{
            width: '140px',
            height: '140px',
            borderRadius: '50%',
            objectFit: 'cover',
            margin: '0 auto 24px',
            boxShadow: '0 8px 28px rgba(37, 99, 235, 0.25)',
            border: '2px solid rgba(59, 130, 246, 0.4)',
            display: 'block'
          }}
        />

        <h1 style={{
          fontFamily: 'var(--font-display)',
          fontSize: '3.2rem',
          fontWeight: 800,
          color: 'var(--primary)',
          lineHeight: 1.2,
          marginBottom: '15px',
          letterSpacing: '-0.02em'
        }}>
          THE QS HUB
        </h1>

        <p style={{
          color: 'var(--text-secondary)',
          fontSize: '1.2rem',
          maxWidth: '700px',
          margin: '0 auto 32px',
          lineHeight: 1.6,
          fontWeight: 500
        }}>
          {isArabic
            ? 'مساعد ذكي مدعوم بالذكاء الاصطناعي لحصر الكميات، والتدفق النقدي، والجداول الزمنية لمشاريع الفلل وفقاً لأنظمة واشتراطات دولة الإمارات.'
            : 'AI-powered assistant for quantity takeoff, cash flow & work programs for villa projects as per UAE regulations.'}
        </p>

        <button className="btn btn-primary" onClick={onGetStarted} style={{ padding: '12px 34px', fontSize: '1.02rem', fontWeight: 700 }}>
          {isArabic ? (
            <>ابدأ مشروعك الأول <span style={{ color: '#fecaca', fontWeight: 800 }}>مجاناً</span></>
          ) : (
            <>Start your 1st project <span style={{ color: '#fecaca', fontWeight: 800 }}>for free</span></>
          )}
        </button>
      </section>

      {/* Core Features Grid */}
      <section className="lp-section">
        <h3 className="lp-section-title">
          {isArabic ? 'من مهندسي حصر الكميات إلى مهندسي حصر الكميات' : 'From quantity surveyors to the quantity surveyors'}
        </h3>

        <div className="features-grid" style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(280px, 1fr))', gap: '24px' }}>
          {features.map((f) => {
            const Icon = f.icon;
            return (
              <div key={f.key} className="glass-card lp-feature-card">
                <div className="lp-icon-box" style={{ backgroundColor: f.iconBg, color: f.iconColor }}>
                  <Icon size={28} fill={f.iconFill || 'none'} />
                </div>
                <h4 style={{ fontWeight: 800, fontSize: '1.15rem', marginBottom: '12px', textTransform: 'uppercase', color: 'var(--text-primary)' }}>
                  {f.title}
                </h4>
                <p style={{ fontSize: '0.9rem', color: 'var(--text-secondary)', lineHeight: 1.6 }}>
                  {f.desc}
                </p>
              </div>
            );
          })}
        </div>
      </section>

      {/* Customer Testimonials */}
      <section className="lp-section" style={{ maxWidth: '1050px' }}>
        <div style={{ textAlign: 'center', marginBottom: '32px' }}>
          <div style={{
            display: 'inline-flex',
            alignItems: 'center',
            gap: '6px',
            padding: '4px 14px',
            borderRadius: '20px',
            background: 'rgba(234, 179, 8, 0.12)',
            color: '#eab308',
            fontWeight: 700,
            fontSize: '0.82rem',
            marginBottom: '10px'
          }}>
            <Star size={14} fill="#eab308" />
            {isArabic ? 'تقييم 5.0 من مهندسي ومقاولي الإمارات' : '5.0 Rating from UAE Engineers & Contractors'}
          </div>
          <h3 style={{ fontSize: '1.9rem', fontWeight: 800, fontFamily: 'var(--font-display)', color: 'var(--text-primary)' }}>
            {isArabic ? 'ماذا يقول مهندسو حصر الكميات عنا؟' : 'What Estimators & Project Directors Say'}
          </h3>
          <p style={{ color: 'var(--text-secondary)', fontSize: '0.92rem', marginTop: '6px' }}>
            {isArabic ? 'تجارب حقيقية معتمدة من مكاتب الاستشارات وشركات المقاولات' : 'Verified testimonials from construction firms across Dubai, Abu Dhabi, Sharjah & Ajman'}
          </p>
        </div>

        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(300px, 1fr))', gap: '20px', marginBottom: '24px' }}>
          {reviewsToRender.map((r) => (
            <div
              key={r.id}
              className="glass-card"
              style={{ padding: '24px', borderRadius: '14px', display: 'flex', flexDirection: 'column', justifyContent: 'space-between' }}
            >
              <div>
                <div style={{ display: 'flex', alignItems: 'center', gap: '3px', marginBottom: '12px' }}>
                  {[...Array(r.rating || 5)].map((_, i) => (
                    <Star key={i} size={15} fill="#eab308" color="#eab308" />
                  ))}
                </div>
                {r.review_title && (
                  <h4 style={{ fontSize: '0.98rem', fontWeight: 700, color: 'var(--text-primary)', marginBottom: '8px' }}>
                    "{r.review_title}"
                  </h4>
                )}
                <p style={{ fontSize: '0.88rem', color: 'var(--text-secondary)', lineHeight: 1.6, marginBottom: '18px' }}>
                  {r.review_text}
                </p>
              </div>

              <div style={{ display: 'flex', alignItems: 'center', gap: '10px', paddingTop: '12px', borderTop: '1px solid var(--border-color)' }}>
                <div className="mono" style={{
                  width: '36px',
                  height: '36px',
                  borderRadius: '50%',
                  backgroundColor: 'var(--primary)',
                  color: '#ffffff',
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                  fontWeight: 700,
                  fontSize: '0.85rem',
                  flexShrink: 0
                }}>
                  {r.user_name ? r.user_name.charAt(0).toUpperCase() : 'E'}
                </div>
                <div>
                  <div style={{ fontWeight: 700, fontSize: '0.88rem', color: 'var(--text-primary)', display: 'flex', alignItems: 'center', gap: '5px' }}>
                    {r.user_name}
                    <CheckCircle2 size={13} color="var(--primary)" />
                  </div>
                  <div style={{ fontSize: '0.75rem', color: 'var(--text-secondary)' }}>
                    {r.user_role}{r.company ? ` · ${r.company}` : ''}
                  </div>
                </div>
              </div>
            </div>
          ))}
        </div>

        {onOpenReviews && (
          <div style={{ textAlign: 'center' }}>
            <button onClick={() => onOpenReviews('reviews')} className="btn btn-secondary" style={{ padding: '10px 22px', fontSize: '0.88rem', gap: '8px' }}>
              <MessageSquare size={16} />
              {isArabic ? 'عرض جميع المراجعات أو إرسال استفسار' : 'View All Reviews & Submit Inquiry'}
              {isArabic ? <ArrowLeft size={15} /> : <ArrowRight size={15} />}
            </button>
          </div>
        )}
      </section>

      {/* Platform Explanation Video (Above Pricing) */}
      <section className="lp-section">
        <div style={{ textAlign: 'center', marginBottom: '26px' }}>
          <div style={{
            display: 'inline-flex',
            alignItems: 'center',
            gap: '6px',
            padding: '5px 14px',
            borderRadius: '20px',
            backgroundColor: 'var(--primary-subtle)',
            color: 'var(--primary)',
            fontWeight: 700,
            fontSize: '0.82rem',
            marginBottom: '10px'
          }}>
            <PlayCircle size={15} />
            {isArabic ? 'جولة عملية داخل المنصة' : 'Live Platform Walkthrough'}
          </div>
          <h3 style={{ fontSize: '1.85rem', fontWeight: 800, fontFamily: 'var(--font-display)', color: 'var(--text-primary)', marginBottom: '8px' }}>
            {isArabic ? 'شاهد كيف تعمل THE QS HUB خطوة بخطوة' : 'See How THE QS HUB Works Step by Step'}
          </h3>
          <p style={{ color: 'var(--text-secondary)', fontSize: '0.94rem', maxWidth: '700px', margin: '0 auto', lineHeight: 1.6 }}>
            {isArabic
              ? 'عرض مرئي سريع لرحلة المهندس من رفع مخططات الفيلا حتى استخراج جداول الكميات والجدول الزمني والتدفق النقدي.'
              : 'A quick visual walkthrough from uploading villa drawings to generating BOQ, CPM Work Programme, and Cash Flow.'}
          </p>
        </div>

        <div className="glass-panel" style={{ padding: '12px', borderRadius: '16px', boxShadow: 'var(--shadow-lg)' }}>
          <video
            src="/qshub-demo.mp4"
            controls
            autoPlay
            muted
            loop
            playsInline
            preload="metadata"
            style={{ width: '100%', height: 'auto', display: 'block', borderRadius: '10px', backgroundColor: '#020617' }}
          >
            {isArabic ? 'متصفحك لا يدعم تشغيل الفيديو مباشرة.' : 'Your browser does not support HTML5 video playback.'}
          </video>
        </div>
      </section>

      {/* Pricing Tiers */}
      <section className="lp-section">
        <h3 className="lp-section-title">
          {isArabic ? 'خطط الاشتراك والأسعار' : 'Pricing & Subscription'}
        </h3>

        <div className="pricing-grid" style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))', gap: '20px' }}>
          {pricingTiers.map((tier) => (
            <div key={tier.code} className="glass-card lp-pricing-card">
              {tier.ribbon && (
                <div style={{
                  position: 'absolute',
                  top: '-12px',
                  left: '50%',
                  transform: 'translateX(-50%)',
                  backgroundColor: 'var(--success)',
                  color: '#ffffff',
                  fontSize: '0.8rem',
                  fontWeight: 700,
                  padding: '4px 12px',
                  borderRadius: '14px',
                  whiteSpace: 'nowrap',
                  zIndex: 10
                }}>
                  {tier.ribbon}
                </div>
              )}

              <span className="mono" style={{
                fontSize: '0.82rem',
                fontWeight: 700,
                color: tier.codeColor || 'var(--text-muted)',
                display: 'block',
                marginTop: tier.ribbon ? '10px' : '0'
              }}>
                {tier.code}
              </span>

              {tier.strike && (
                <div className="mono" style={{ textDecoration: 'line-through', opacity: 0.5, fontSize: '0.88rem', marginTop: '5px' }}>
                  {tier.strike}
                </div>
              )}

              <h3 className="mono" style={{ fontSize: '1.9rem', fontWeight: 800, margin: '6px 0', color: tier.priceColor }}>
                {tier.price}
              </h3>
              <p style={{ fontSize: '0.85rem', color: 'var(--text-secondary)', marginBottom: '14px' }}>
                {tier.period}
              </p>

              <hr className="lp-divider" />

              <h4 style={{ fontWeight: 700, color: tier.quotaColor || 'var(--text-primary)' }}>
                {tier.quota}
              </h4>

              {tier.promo && (
                <div style={{
                  backgroundColor: 'rgba(220, 38, 38, 0.1)',
                  color: 'var(--error)',
                  fontSize: '0.74rem',
                  fontWeight: 700,
                  padding: '5px 8px',
                  borderRadius: '8px',
                  marginTop: '10px',
                  display: 'inline-block'
                }}>
                  {isArabic ? 'خصم 50% لأول شهر' : '50% OFF 1ST MONTH'}
                  <div className="mono" style={{ fontSize: '0.68rem', marginTop: '2px', opacity: 0.9 }}>
                    {isArabic ? 'كود الخصم: QTO2026' : 'Code: QTO2026'}
                  </div>
                </div>
              )}
            </div>
          ))}
        </div>
      </section>

      {/* Footer */}
      <footer className="lp-footer">
        <div style={{ display: 'flex', justifyContent: 'center', gap: '20px', marginBottom: '14px', flexWrap: 'wrap' }}>
          <button onClick={() => setActiveModal('privacy')} className="lp-footer-link">
            {isArabic ? 'سياسة الخصوصية' : 'Privacy Policy'}
          </button>
          <button onClick={() => setActiveModal('terms')} className="lp-footer-link">
            {isArabic ? 'شروط الاستخدام' : 'Terms of Use'}
          </button>
          <button onClick={() => setActiveModal('refund')} className="lp-footer-link">
            {isArabic ? 'سياسة الاسترداد' : 'Refund Policy'}
          </button>
        </div>
        <p style={{ fontSize: '0.8rem', color: 'var(--text-muted)' }}>
          © 2026 THE QS HUB. All rights reserved. <br />
          For support, contact us at: support@qshub.online
        </p>
      </footer>

      <PrivacyModal isOpen={activeModal === 'privacy'} onClose={() => setActiveModal(null)} isArabic={isArabic} />
      <TermsModal isOpen={activeModal === 'terms'} onClose={() => setActiveModal(null)} isArabic={isArabic} />
      <RefundModal isOpen={activeModal === 'refund'} onClose={() => setActiveModal(null)} isArabic={isArabic} />
    </div>
  );
}
