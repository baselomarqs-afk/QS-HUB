import { useState, useEffect, useCallback } from 'react';
import Auth from './components/Auth';
import Dashboard from './components/Dashboard';
import About from './components/About';
import Workflow from './components/Workflow';
import MarketPrices from './components/MarketPrices';
import PlanComparison from './components/PlanComparison';
import Billing from './components/Billing';
import LandingPage from './components/LandingPage';
import SarahChat from './components/SarahChat';
import logoImg from './assets/logo.png';
import Admin from './components/Admin';
import QsAssistant from './components/QsAssistant';
import Projects from './components/Projects';
import Programme from './components/Programme';
import CashFlow from './components/CashFlow';
import ReviewsAndInquiries from './components/ReviewsAndInquiries';
import {
  LayoutDashboard, Folder, Play, BarChart2, Eye, LogOut, Globe, Moon, Sun, CreditCard, Shield, Bot, Menu, X, CalendarDays, Wallet, Info, Star
} from 'lucide-react';

export default function App() {
  const [token, setToken] = useState(localStorage.getItem('qto_token') || '');
  const [user, setUser] = useState(null);
  const [page, setPage] = useState(() =>
    new URLSearchParams(window.location.search).get('payment_success') === '1' ? 'billing' : 'dashboard'
  );
  const [pageParams, setPageParams] = useState(null);
  const [selectedProject, setSelectedProject] = useState(null);
  const [isArabic, setIsArabic] = useState(false);
  const [isDark, setIsDark] = useState(true);
  const [showAuth, setShowAuth] = useState(false);
  const [guestReviewsTab, setGuestReviewsTab] = useState(null);
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);
  const [moduleProjectName, setModuleProjectName] = useState({ programme: '', cashflow: '' });
  const [activeModules, setActiveModules] = useState({ programme: false, cashflow: false });
  const [completedSessions, setCompletedSessions] = useState({ workflow: false, programme: false, cashflow: false });
  const [moduleSessionSeq, setModuleSessionSeq] = useState({ programme: 0, cashflow: 0 });
  const [paymentSuccess, setPaymentSuccess] = useState(() =>
    new URLSearchParams(window.location.search).get('payment_success') === '1'
  );

  // Centralized navigation: automatically deactivate any tool tab once its completed
  // project session is left, so users must start a new project from Dashboard.
  const handleNavigate = useCallback((newPage, params = null) => {
    if (page === 'workflow' && newPage !== 'workflow' && completedSessions.workflow) {
      setSelectedProject(null);
      setCompletedSessions((s) => ({ ...s, workflow: false }));
    }
    if (page === 'programme' && newPage !== 'programme' && completedSessions.programme) {
      setActiveModules((m) => ({ ...m, programme: false }));
      setCompletedSessions((s) => ({ ...s, programme: false }));
    }
    if (page === 'cashflow' && newPage !== 'cashflow' && completedSessions.cashflow) {
      setActiveModules((m) => ({ ...m, cashflow: false }));
      setCompletedSessions((s) => ({ ...s, cashflow: false }));
    }
    setPage(newPage);
    setPageParams(params);
  }, [page, completedSessions]);

  const handleLogout = useCallback(() => {
    localStorage.removeItem('qto_token');
    localStorage.removeItem('qto_user');
    setToken('');
    setUser(null);
    setSelectedProject(null);
    setActiveModules({ programme: false, cashflow: false });
    setCompletedSessions({ workflow: false, programme: false, cashflow: false });
    setPage('dashboard');
    setPageParams(null);
  }, []);

  useEffect(() => {
    // Clean URL after Dodo payment redirect (initial page/paymentSuccess handled lazily)
    const params = new URLSearchParams(window.location.search);
    if (params.get('payment_success') === '1') {
      window.history.replaceState({}, '', window.location.pathname);
    }
  }, []);

  useEffect(() => {
    if (!token) return;
    let active = true;
    (async () => {
      try {
        const res = await fetch("/api/auth/profile", {
          headers: { 'Authorization': `Bearer ${token}` }
        });
        const data = await res.json();
        if (!active) return;
        if (res.ok) {
          setUser(data);
        } else {
          // Token invalid, logout
          handleLogout();
        }
      } catch (err) {
        console.error(err);
      }
    })();

    // Auto-refresh session token every 20 minutes so long QTO runs never hit 401 Session Expired
    const refreshId = setInterval(async () => {
      const curTok = localStorage.getItem('qto_token');
      if (!curTok) return;
      try {
        const r = await fetch("/api/auth/refresh", {
          method: "POST",
          headers: { 'Authorization': `Bearer ${curTok}` }
        });
        if (r.ok) {
          const j = await r.json();
          if (j?.token && active) {
            localStorage.setItem('qto_token', j.token);
            setToken(j.token);
          }
        }
      } catch { /* ignore transient network hiccup */ }
    }, 20 * 60 * 1000);

    return () => { active = false; clearInterval(refreshId); };
  }, [token, handleLogout]);

  useEffect(() => {
    // Apply dark mode class to body
    if (isDark) {
      document.body.classList.add('dark-mode');
    } else {
      document.body.classList.remove('dark-mode');
    }
  }, [isDark]);

  const handleLoginSuccess = (authToken, userData) => {
    setToken(authToken);
    setUser(userData);
    handleNavigate('dashboard');
  };

  const handleSelectProject = useCallback((proj) => {
    setSelectedProject(proj);
    setCompletedSessions((s) => ({ ...s, workflow: false }));
  }, []);

  const handleStartModuleProject = (module, name) => {
    setModuleProjectName(prev => ({ ...prev, [module]: name }));
    setModuleSessionSeq(prev => ({ ...prev, [module]: prev[module] + 1 }));
    setActiveModules(prev => ({ ...prev, [module]: true }));
    setCompletedSessions(prev => ({ ...prev, [module]: false }));
    handleNavigate(module);
  };

  // Each of the 3 tools is strictly independent and active ONLY while an unfinished
  // project session is open (deactivated once completed & exited).
  const isWorkflowActive = selectedProject !== null;
  const isProgrammeActive = activeModules.programme;
  const isCashflowActive = activeModules.cashflow;

  if (!token) {
    if (guestReviewsTab) {
      return (
        <div style={{ backgroundColor: 'var(--bg-primary)', minHeight: '100vh' }}>
          <ReviewsAndInquiries 
            isArabic={isArabic} 
            user={null} 
            onBack={() => setGuestReviewsTab(null)} 
            initialTab={guestReviewsTab}
          />
        </div>
      );
    }
    if (!showAuth) {
      return (
        <LandingPage 
          isArabic={isArabic} 
          setIsArabic={setIsArabic}
          isDark={isDark}
          setIsDark={setIsDark}
          onGetStarted={() => setShowAuth(true)}
          onOpenReviews={(tab) => setGuestReviewsTab(tab || 'reviews')} 
        />
      );
    }
    return (
      <div style={{ position: 'relative' }}>
        <button 
          onClick={() => setShowAuth(false)}
          className="btn btn-secondary" 
          style={{ position: 'absolute', top: '20px', left: isArabic ? 'auto' : '20px', right: isArabic ? '20px' : 'auto', zIndex: 10 }}
        >
          {isArabic ? 'الرئيسية' : 'Home'}
        </button>
        <Auth onLoginSuccess={handleLoginSuccess} isArabic={isArabic} />
      </div>
    );
  }


  return (
    <div className="dashboard-grid" style={{ direction: isArabic ? 'rtl' : 'ltr' }}>
      
      {/* Mobile Hamburger Button */}
      <button 
        className="mobile-menu-btn"
        onClick={() => setMobileMenuOpen(!mobileMenuOpen)}
        aria-label="Toggle menu"
      >
        {mobileMenuOpen ? <X size={22} /> : <Menu size={22} />}
      </button>

      {/* Mobile Overlay */}
      {mobileMenuOpen && (
        <div 
          className="mobile-overlay"
          onClick={() => setMobileMenuOpen(false)}
        />
      )}

      {/* Sidebar Navigation */}
      <aside className={`sidebar ${mobileMenuOpen ? 'sidebar-open' : ''}`} style={{
        background: 'var(--bg-secondary)',
        borderRight: isArabic ? 'none' : '1px solid var(--border-color)',
        borderLeft: isArabic ? '1px solid var(--border-color)' : 'none',
        display: 'flex',
        flexDirection: 'column',
        justifyContent: 'space-between',
        padding: '18px 14px',
        height: '100vh',
        position: 'sticky',
        top: 0,
        overflowY: 'auto'
      }}>
        <div style={{ display: 'flex', flexDirection: 'column', gap: '18px' }}>
          {/* Brand Header */}
          <div style={{ display: 'flex', alignItems: 'center', gap: '10px', padding: '4px 6px' }}>
            <img
              src={logoImg}
              alt="THE QS HUB"
              style={{
                width: '32px',
                height: '32px',
                borderRadius: '6px',
                objectFit: 'cover',
                border: '1px solid var(--border-color)'
              }}
            />
            <div>
              <div style={{ fontFamily: 'var(--font-display)', fontSize: '0.96rem', fontWeight: 700, color: 'var(--text-primary)', letterSpacing: '-0.02em', lineHeight: 1.15 }}>THE QS HUB</div>
              <div className="mono" style={{ fontSize: '0.64rem', color: 'var(--text-muted)', letterSpacing: '0.04em' }}>UAE QS SUITE</div>
            </div>
          </div>

          {/* Language Switch */}
          <button
            className="btn btn-secondary"
            onClick={() => setIsArabic(!isArabic)}
            style={{ width: '100%', gap: '7px', fontSize: '0.8rem', padding: '7px 10px' }}
          >
            <Globe size={14} />
            {isArabic ? 'English' : 'العربية'}
          </button>

          {/* Navigation List */}
          <nav style={{ display: 'flex', flexDirection: 'column', gap: '2px' }}>
            <span className="mono" style={{ fontSize: '0.66rem', fontWeight: 600, color: 'var(--text-muted)', textTransform: 'uppercase', letterSpacing: '0.08em', padding: '4px 10px 6px' }}>
              {isArabic ? 'القائمة الرئيسية' : 'Navigation'}
            </span>

            {[
              { id: 'dashboard', icon: LayoutDashboard, label: isArabic ? 'لوحة التحكم' : 'Dashboard' },
              { id: 'about', icon: Info, label: isArabic ? 'نبذة عن المنصة' : 'About' },
              { id: 'projects', icon: Folder, label: isArabic ? 'المشاريع' : 'Projects' },
              { id: 'workflow', icon: Play, label: isArabic ? 'مسار حصر الكميات' : 'QTO Workflow', disabled: !isWorkflowActive },
              { id: 'programme', icon: CalendarDays, label: isArabic ? 'البرنامج الزمني' : 'Work Programme', disabled: !isProgrammeActive },
              { id: 'cashflow', icon: Wallet, label: isArabic ? 'التدفق النقدي' : 'Cash Flow', disabled: !isCashflowActive },
              { id: 'compare', icon: Eye, label: isArabic ? 'مقارنة المخططات' : 'Plan Comparison' },
              { id: 'market', icon: BarChart2, label: isArabic ? 'أسعار السوق' : 'Market Prices' },
              { id: 'billing', icon: CreditCard, label: isArabic ? 'الاشتراكات والفواتير' : 'Billing & Plans' },
              { id: 'qs_assistant', icon: Bot, label: isArabic ? 'مساعد الكميات' : 'QS Assistant' },
              { id: 'reviews', icon: Star, label: isArabic ? 'المراجعات والدعم' : 'Reviews & Support' },
              ...(user && user.role === 'admin' ? [{ id: 'admin', icon: Shield, label: isArabic ? 'لوحة المسؤول' : 'Admin Panel' }] : []),
            ].map((item) => {
              const Icon = item.icon;
              const active = page === item.id;
              return (
                <button
                  key={item.id}
                  onClick={() => {
                    if (!item.disabled) {
                      handleNavigate(item.id);
                      setMobileMenuOpen(false);
                    }
                  }}
                  disabled={item.disabled}
                  style={{
                    display: 'flex',
                    alignItems: 'center',
                    gap: '10px',
                    width: '100%',
                    padding: '9px 10px',
                    borderRadius: '6px',
                    border: 'none',
                    borderLeft: !isArabic ? (active ? '2px solid var(--primary)' : '2px solid transparent') : 'none',
                    borderRight: isArabic ? (active ? '2px solid var(--primary)' : '2px solid transparent') : 'none',
                    background: active ? 'var(--bg-elevated)' : 'transparent',
                    color: active ? 'var(--text-primary)' : 'var(--text-secondary)',
                    fontWeight: active ? 600 : 500,
                    fontSize: '0.855rem',
                    cursor: item.disabled ? 'not-allowed' : 'pointer',
                    opacity: item.disabled ? 0.42 : 1,
                    textAlign: isArabic ? 'right' : 'left',
                    transition: 'background-color 0.12s ease, color 0.12s ease',
                  }}
                >
                  <Icon size={16} style={{ color: active ? 'var(--primary)' : 'var(--text-muted)', flexShrink: 0 }} />
                  <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{item.label}</span>
                </button>
              );
            })}
          </nav>
        </div>

        {/* Sidebar Footer (Profile / Theme / Logout) */}
        <div style={{ display: 'flex', flexDirection: 'column', gap: '10px', borderTop: '1px solid var(--border-color)', paddingTop: '12px' }}>
          {user && (
            <div style={{ padding: '4px 6px', display: 'flex', alignItems: 'center', gap: '9px' }}>
              <div className="mono" style={{
                width: '30px',
                height: '30px',
                borderRadius: '6px',
                backgroundColor: 'var(--bg-elevated)',
                border: '1px solid var(--border-strong)',
                color: 'var(--text-primary)',
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
                fontWeight: 600,
                fontSize: '0.76rem',
                flexShrink: 0
              }}>{user.email.substring(0, 2).toUpperCase()}</div>
              <div style={{ overflow: 'hidden' }}>
                <p style={{ fontSize: '0.8rem', fontWeight: 600, color: 'var(--text-primary)', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>{user.name || user.email}</p>
                <p className="mono" style={{ fontSize: '0.68rem', color: 'var(--text-muted)' }}>{user.plan?.name || 'Free Plan'}</p>
              </div>
            </div>
          )}

          <div style={{ display: 'flex', gap: '6px' }}>
            <button
              className="btn btn-secondary"
              onClick={() => setIsDark(!isDark)}
              style={{ flex: 1, padding: '7px', fontSize: '0.78rem' }}
              title={isDark ? 'Switch to Light Mode' : 'Switch to Dark Mode'}
            >
              {isDark ? <Sun size={14} /> : <Moon size={14} />}
            </button>

            <button
              className="btn btn-secondary"
              onClick={handleLogout}
              style={{ flex: 1, padding: '7px', color: 'var(--error)' }}
              title={isArabic ? 'تسجيل الخروج' : 'Sign Out'}
            >
              <LogOut size={14} />
            </button>
          </div>
        </div>
      </aside>

      {/* Main Body Content */}
      <main style={{ minHeight: '100vh', overflowY: 'auto', backgroundColor: 'var(--bg-primary)' }}>
        {page === 'dashboard' && (
          <Dashboard 
            token={token} 
            isArabic={isArabic} 
            onSelectProject={handleSelectProject}
            onNavigate={handleNavigate}
            onStartModuleProject={handleStartModuleProject}
            user={user}
            onUserUpdate={(updated) => setUser(updated)}
          />
        )}
        {page === 'projects' && (
          <Projects 
            key={pageParams?.tab || 'qto'}
            token={token} 
            isArabic={isArabic} 
            onSelectProject={handleSelectProject}
            onNavigate={handleNavigate}
            initialTab={pageParams?.tab}
          />
        )}
        {page === 'workflow' && (
          <Workflow 
            key={selectedProject?.id || 'none'}
            token={token} 
            project={selectedProject} 
            isArabic={isArabic}
            onNavigate={handleNavigate}
            onProjectComplete={() => setCompletedSessions(prev => ({ ...prev, workflow: true }))}
          />
        )}
        {page === 'programme' && (
          <Programme 
            key={`prog-${moduleSessionSeq.programme}-${pageParams?.loadData?.id ?? 'new'}`}
            token={token} 
            isArabic={isArabic} 
            initialProjectName={moduleProjectName.programme}
            onClearInitialName={() => setModuleProjectName(prev => ({ ...prev, programme: '' }))}
            onStartProject={() => setActiveModules(prev => ({ ...prev, programme: true }))}
            onProjectComplete={() => setCompletedSessions(prev => ({ ...prev, programme: true }))}
            onNavigate={handleNavigate}
            initialLoadData={pageParams?.loadData}
            onClearInitialLoadData={() => setPageParams(null)}
          />
        )}
        {page === 'cashflow' && (
          <CashFlow 
            key={`cf-${moduleSessionSeq.cashflow}-${pageParams?.loadData?.id ?? 'new'}`}
            token={token} 
            isArabic={isArabic} 
            initialProjectName={moduleProjectName.cashflow}
            onClearInitialName={() => setModuleProjectName(prev => ({ ...prev, cashflow: '' }))}
            onStartProject={() => setActiveModules(prev => ({ ...prev, cashflow: true }))}
            onProjectComplete={() => setCompletedSessions(prev => ({ ...prev, cashflow: true }))}
            onNavigate={handleNavigate}
            initialLoadData={pageParams?.loadData}
            onClearInitialLoadData={() => setPageParams(null)}
          />
        )}
        {page === 'market' && <MarketPrices token={token} isArabic={isArabic} user={user} />}
        {page === 'compare' && <PlanComparison token={token} isArabic={isArabic} />}
        {page === 'billing' && <Billing token={token} isArabic={isArabic} user={user} onLogout={handleLogout} paymentSuccess={paymentSuccess} onPaymentSuccessHandled={() => setPaymentSuccess(false)} />}
        {page === 'qs_assistant' && <QsAssistant token={token} isArabic={isArabic} />}
        {page === 'reviews' && <ReviewsAndInquiries isArabic={isArabic} user={user} onBack={() => handleNavigate('dashboard')} initialTab={pageParams?.tab || 'reviews'} />}
        {page === 'about' && <About isArabic={isArabic} onNavigate={setPage} />}
        {page === 'admin' && <Admin token={token} isArabic={isArabic} />}

      </main>

      {/* Floating Customer Support Widget */}
      <SarahChat token={token} isArabic={isArabic} />
    </div>
  );
}
