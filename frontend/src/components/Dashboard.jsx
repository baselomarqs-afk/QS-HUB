import { useState, useEffect, useCallback } from 'react';
import { Plus, ShieldAlert, Play, CalendarDays, Wallet, AlertTriangle, RotateCcw, Trash2, ArrowRight, ArrowLeft, CheckCircle2, Pencil, Check, X } from 'lucide-react';

export default function Dashboard({ token, isArabic, onSelectProject, onNavigate, onStartModuleProject, user, onUserUpdate }) {
  const [qtoProjName, setQtoProjName] = useState('');
  const [programmeProjName, setProgrammeProjName] = useState('');
  const [cashflowProjName, setCashflowProjName] = useState('');
  const [creating, setCreating] = useState(false);
  const [activeProject, setActiveProject] = useState(null);
  const [details, setDetails] = useState(null);
  const [programmeAccess, setProgrammeAccess] = useState(null);
  const [cashflowAccess, setCashflowAccess] = useState(null);
  const [paymentMsg, setPaymentMsg] = useState('');
  const [paymentTone, setPaymentTone] = useState('info');
  const [isEditingName, setIsEditingName] = useState(false);
  const [editedName, setEditedName] = useState('');
  const [savingName, setSavingName] = useState(false);

  const fetchSubscriptionDetails = useCallback(async () => {
    try {
      const res = await fetch("/api/billing/subscription", {
        headers: { 'Authorization': `Bearer ${token}` }
      });
      const data = await res.json();
      if (res.ok) setDetails(data);
    } catch (err) {
      console.error(err);
    }
  }, [token]);

  const fetchModuleAccess = useCallback(async () => {
    try {
      const pRes = await fetch("/api/billing/feature-access?feature=programme", {
        headers: { 'Authorization': `Bearer ${token}` }
      });
      if (pRes.ok) setProgrammeAccess(await pRes.json());

      const cRes = await fetch("/api/billing/feature-access?feature=cashflow", {
        headers: { 'Authorization': `Bearer ${token}` }
      });
      if (cRes.ok) setCashflowAccess(await cRes.json());
    } catch (err) {
      console.error(err);
    }
  }, [token]);

  const fetchActiveProjectState = useCallback(async () => {
    try {
      const res = await fetch("/api/projects/active", {
        headers: { 'Authorization': `Bearer ${token}` }
      });
      const data = await res.json();
      if (res.ok && data.has_active) {
        if (data.state_data && typeof data.state_data === 'string') {
          try {
            data.state_data = JSON.parse(data.state_data);
          } catch (e) {
            console.error("Error parsing active project state_data:", e);
          }
        }
        if ((data.current_step || 1) < 7) {
          data.project_id = data.project_id || data.state_data?.project_id;
          setActiveProject(data);
        } else {
          setActiveProject(null);
        }
      }
    } catch (err) {
      console.error(err);
    }
  }, [token]);

  const activateAfterPayment = useCallback(async () => {
    await Promise.resolve();
    setPaymentTone('info');
    setPaymentMsg(isArabic
      ? 'جاري تفعيل اشتراكك، قد يستغرق بضع ثوانٍ...'
      : 'Activating your subscription, please wait a few seconds...');
    const features = ['qto', 'programme', 'cashflow'];
    for (let attempt = 0; attempt < 8; attempt++) {
      let anyActive = false;
      for (const feature of features) {
        try {
          const res = await fetch(`/api/billing/activate?feature=${feature}`, {
            method: 'POST',
            headers: { 'Authorization': `Bearer ${token}` }
          });
          if (res.ok) {
            const data = await res.json();
            if (data.active || data.addons > 0) anyActive = true;
          }
        } catch (err) {
          console.error('activate error', err);
        }
      }
      await fetchSubscriptionDetails();
      await fetchModuleAccess();
      if (anyActive) {
        setPaymentTone('success');
        setPaymentMsg(isArabic ? 'تم تفعيل اشتراكك بنجاح.' : 'Your subscription is now active.');
        setTimeout(() => setPaymentMsg(''), 5000);
        return;
      }
      await new Promise(r => setTimeout(r, 2500));
    }
    setPaymentTone('warning');
    setPaymentMsg(isArabic
      ? 'تم الدفع لكن التفعيل يتأخر قليلاً. حدّث الصفحة بعد دقيقة، وإن استمر تواصل معنا.'
      : 'Payment received, activation is pending. Refresh in a minute or contact support.');
  }, [token, isArabic, fetchSubscriptionDetails, fetchModuleAccess]);

  useEffect(() => {
    let cancelled = false;
    const params = new URLSearchParams(window.location.search);
    const isPaymentReturn = params.get('payment_success') === '1';
    if (isPaymentReturn) {
      window.history.replaceState({}, '', window.location.pathname);
    }

    (async () => {
      await Promise.resolve();
      if (cancelled) return;
      fetchActiveProjectState();
      fetchSubscriptionDetails();
      fetchModuleAccess();
      if (isPaymentReturn) activateAfterPayment();
    })();

    const handleVisibility = () => {
      if (!document.hidden) {
        fetchSubscriptionDetails();
        fetchModuleAccess();
      }
    };
    document.addEventListener('visibilitychange', handleVisibility);
    return () => {
      cancelled = true;
      document.removeEventListener('visibilitychange', handleVisibility);
    };
  }, [fetchActiveProjectState, fetchSubscriptionDetails, fetchModuleAccess, activateAfterPayment]);

  const handleCheckout = async (tier, feature = 'qto') => {
    try {
      const res = await fetch(`/api/billing/checkout?tier=${tier}&feature=${feature}`, {
        headers: { 'Authorization': `Bearer ${token}` }
      });
      const data = await res.json();
      if (res.ok && data.checkout_url) {
        window.open(data.checkout_url, '_blank');
      } else {
        alert(data.detail || 'Could not generate checkout link.');
      }
    } catch (err) {
      alert(`Error: ${err.message}`);
    }
  };

  const handleCreateProject = async (e) => {
    e.preventDefault();
    if (!qtoProjName.trim() || creating) return;

    setCreating(true);
    try {
      const res = await fetch("/api/projects", {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'Authorization': `Bearer ${token}`
        },
        body: JSON.stringify({
          project_name: qtoProjName.trim(),
          current_step: 1
        })
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || 'Failed to create project.');

      onSelectProject({ id: data.project_id, name: qtoProjName.trim(), current_step: 1 });
      onNavigate('workflow');
    } catch (err) {
      alert(err.message);
    } finally {
      setCreating(false);
      setQtoProjName('');
    }
  };

  const handleResumeActive = () => {
    if (activeProject) {
      onSelectProject({
        id: activeProject.project_id || activeProject.state_data?.project_id,
        name: activeProject.state_data?.project_name || 'Villa Project',
        current_step: activeProject.current_step
      });
      onNavigate('workflow');
    }
  };

  const handleClearActive = async () => {
    try {
      const res = await fetch("/api/projects/active", {
        method: 'DELETE',
        headers: { 'Authorization': `Bearer ${token}` }
      });
      if (res.ok) setActiveProject(null);
    } catch (err) {
      console.error(err);
    }
  };

  const isAdmin = user && user.role === 'admin';
  const rawName = user ? (user.name || (user.email ? user.email.split('@')[0] : '')) : '';
  const displayUserName = rawName ? rawName.charAt(0).toUpperCase() + rawName.slice(1) : '';
  const StartIcon = isArabic ? ArrowLeft : ArrowRight;

  const handleStartEditName = () => {
    setEditedName(rawName);
    setIsEditingName(true);
  };

  const handleSaveName = async (e) => {
    if (e) e.preventDefault();
    const trimmed = editedName.trim();
    if (!trimmed || savingName) return;
    setSavingName(true);
    try {
      const res = await fetch('/api/auth/profile', {
        method: 'PUT',
        headers: {
          'Content-Type': 'application/json',
          'Authorization': `Bearer ${token}`
        },
        body: JSON.stringify({ name: trimmed })
      });
      if (res.ok) {
        if (onUserUpdate && user) {
          onUserUpdate({ ...user, name: trimmed });
        }
        setIsEditingName(false);
      } else {
        const data = await res.json().catch(() => ({}));
        alert(data.detail || (isArabic ? 'تعذّر تحديث الاسم' : 'Failed to update username'));
      }
    } catch (err) {
      alert(err.message);
    } finally {
      setSavingName(false);
    }
  };

  const toolCards = [
    {
      key: 'qto',
      code: '01',
      accent: 'var(--primary)',
      icon: Play,
      title: isArabic ? 'مسار حصر الكميات (QTO)' : 'QTO Workflow',
      desc: isArabic
        ? 'رفع المخططات الإنشائية والمعمارية، التصنيف، استخراج الكميات وتصدير جدول BOQ بمعادلات حيّة.'
        : 'Upload structural & architectural drawings, verify dimensions, and export live-formula Excel BOQs.',
      used: details?.usage?.projects,
      limit: details?.project_limit,
      planTier: details?.plan_tier,
      canCreate: details?.can_create,
      ready: !!details,
      projName: qtoProjName,
      setProjName: setQtoProjName,
      submitting: creating,
      onSubmit: handleCreateProject
    },
    {
      key: 'programme',
      code: '02',
      accent: 'var(--success)',
      icon: CalendarDays,
      title: isArabic ? 'البرنامج الزمني (CPM)' : 'Work Programme',
      desc: isArabic
        ? 'إنشاء جداول زمنية ومخططات غانت والمسار الحرج والمراحل الرئيسية لمشاريع الفلل.'
        : 'Build Critical Path schedules, Gantt charts, and construction milestones for UAE villa projects.',
      used: programmeAccess?.projects,
      limit: programmeAccess?.limit,
      planTier: programmeAccess?.plan_tier,
      canCreate: programmeAccess?.can_create,
      ready: !!programmeAccess,
      projName: programmeProjName,
      setProjName: setProgrammeProjName,
      submitting: false,
      onSubmit: (e) => {
        e.preventDefault();
        if (!programmeProjName.trim()) return;
        onStartModuleProject('programme', programmeProjName.trim());
        setProgrammeProjName('');
      }
    },
    {
      key: 'cashflow',
      code: '03',
      accent: 'var(--accent)',
      icon: Wallet,
      title: isArabic ? 'التدفق النقدي (S-Curve)' : 'Cash Flow',
      desc: isArabic
        ? 'توقع التدفقات النقدية الشهرية وجداول الدفعات والاستقطاعات ومنحنيات السحب المالي.'
        : 'Forecast monthly cash flows, payment schedules, retention, and financial S-curves.',
      used: cashflowAccess?.projects,
      limit: cashflowAccess?.limit,
      planTier: cashflowAccess?.plan_tier,
      canCreate: cashflowAccess?.can_create,
      ready: !!cashflowAccess,
      projName: cashflowProjName,
      setProjName: setCashflowProjName,
      submitting: false,
      onSubmit: (e) => {
        e.preventDefault();
        if (!cashflowProjName.trim()) return;
        onStartModuleProject('cashflow', cashflowProjName.trim());
        setCashflowProjName('');
      }
    }
  ];

  return (
    <div className="dashboard-content" style={{ padding: '28px 32px', maxWidth: '1240px', textAlign: isArabic ? 'right' : 'left', direction: isArabic ? 'rtl' : 'ltr' }}>
      {paymentMsg && (
        <div style={{
          padding: '12px 16px',
          marginBottom: '20px',
          backgroundColor: paymentTone === 'warning'
            ? 'rgba(180, 83, 9, 0.08)'
            : paymentTone === 'info'
              ? 'var(--primary-subtle)'
              : 'var(--bg-secondary)',
          border: `1px solid ${
            paymentTone === 'warning'
              ? 'var(--warning)'
              : paymentTone === 'info'
                ? 'var(--primary)'
                : 'var(--success)'
          }`,
          borderRadius: '6px',
          color: paymentTone === 'warning'
            ? 'var(--warning)'
            : paymentTone === 'info'
              ? 'var(--primary)'
              : 'var(--success)',
          fontWeight: 600,
          fontSize: '0.88rem',
          display: 'flex',
          alignItems: 'center',
          gap: '8px'
        }}>
          {paymentTone === 'warning' ? (
            <AlertTriangle size={16} style={{ flexShrink: 0 }} />
          ) : paymentTone === 'info' ? (
            <RotateCcw size={16} style={{ flexShrink: 0 }} />
          ) : (
            <CheckCircle2 size={16} style={{ flexShrink: 0 }} />
          )}
          <span>{paymentMsg}</span>
        </div>
      )}

      {/* Workspace Header */}
      <div style={{ paddingBottom: '20px', borderBottom: '1px solid var(--border-color)', marginBottom: '24px' }}>
        <div className="eyebrow-label" style={{ marginBottom: '6px' }}>
          {isArabic ? 'مساحة العمل الهندسية' : 'WORKSPACE OVERVIEW'}
        </div>
        {isEditingName ? (
          <form onSubmit={handleSaveName} style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap', marginTop: '4px' }}>
            <span style={{ fontSize: '1.45rem', fontWeight: 700, color: 'var(--text-primary)' }}>
              {isArabic ? 'مرحباً م.' : 'Welcome Eng.'}
            </span>
            <input
              type="text"
              className="form-input"
              value={editedName}
              onChange={(e) => setEditedName(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Escape') setIsEditingName(false);
              }}
              placeholder={isArabic ? 'اكتب اسمك...' : 'Enter username...'}
              maxLength={60}
              autoFocus
              style={{ width: '220px', padding: '6px 10px', fontSize: '0.95rem', fontWeight: 600 }}
            />
            <button
              type="submit"
              className="btn btn-primary"
              disabled={savingName || !editedName.trim()}
              style={{ padding: '6px 12px', fontSize: '0.82rem' }}
              title={isArabic ? 'حفظ الاسم' : 'Save username'}
            >
              <Check size={14} />
              {savingName ? (isArabic ? 'جاري الحفظ...' : 'Saving...') : (isArabic ? 'حفظ' : 'Save')}
            </button>
            <button
              type="button"
              className="btn btn-secondary"
              onClick={() => setIsEditingName(false)}
              disabled={savingName}
              style={{ padding: '6px 10px', fontSize: '0.82rem' }}
              title={isArabic ? 'إلغاء' : 'Cancel'}
            >
              <X size={14} />
            </button>
          </form>
        ) : (
          <div style={{ display: 'flex', alignItems: 'center', gap: '10px', flexWrap: 'wrap' }}>
            <h2 style={{ fontSize: '1.65rem', fontWeight: 700, margin: 0 }}>
              {isArabic ? `مرحباً م. ${displayUserName}` : `Welcome Eng. ${displayUserName}`}
            </h2>
            {user && (
              <button
                type="button"
                className="btn btn-secondary"
                onClick={handleStartEditName}
                style={{ padding: '4px 9px', fontSize: '0.75rem', gap: '5px' }}
                title={isArabic ? 'تعديل الاسم' : 'Edit username'}
              >
                <Pencil size={12} />
                {isArabic ? 'تعديل' : 'Edit'}
              </button>
            )}
          </div>
        )}
        <p style={{ color: 'var(--text-secondary)', fontSize: '0.9rem', marginTop: '4px' }}>
          {isArabic
            ? 'ابدأ مشروعاً جديداً في إحدى الأدوات أدناه أو استكمل عملك المحفوظ.'
            : 'Start a new villa project in any module below or resume an in-progress takeoff.'}
        </p>
      </div>

      {/* Recovery Banner if active incomplete project */}
      {activeProject && (
        <div className="glass-panel" style={{
          padding: '16px 20px',
          borderLeft: isArabic ? '1px solid var(--border-color)' : '3px solid var(--primary)',
          borderRight: isArabic ? '3px solid var(--primary)' : '1px solid var(--border-color)',
          marginBottom: '24px',
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'center',
          flexWrap: 'wrap',
          gap: '14px'
        }}>
          <div>
            <h4 style={{ fontWeight: 600, fontSize: '0.94rem', display: 'flex', alignItems: 'center', gap: '8px', margin: 0 }}>
              <ShieldAlert size={16} style={{ color: 'var(--primary)' }} />
              {isArabic ? 'مشروع قيد العمل غير مكتمل' : 'In-progress QTO project found'}
            </h4>
            <p style={{ fontSize: '0.82rem', color: 'var(--text-secondary)', marginTop: '4px' }}>
              {isArabic
                ? `متوقف عند الخطوة ${activeProject.current_step} · آخر تعديل: ${activeProject.updated_at}`
                : `Paused at Step ${activeProject.current_step} · Last updated: ${activeProject.updated_at}`}
            </p>
          </div>
          <div style={{ display: 'flex', gap: '8px' }}>
            <button className="btn btn-primary" onClick={handleResumeActive} style={{ fontSize: '0.84rem' }}>
              <RotateCcw size={14} />
              {isArabic ? 'استكمال المشروع' : 'Resume Project'}
            </button>
            <button className="btn btn-secondary" onClick={handleClearActive} style={{ color: 'var(--error)', fontSize: '0.84rem' }}>
              <Trash2 size={14} />
              {isArabic ? 'مسح الحالة' : 'Clear State'}
            </button>
          </div>
        </div>
      )}

      {/* KPI Summary Bar */}
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))', gap: '14px', marginBottom: '32px' }}>
        <div className="glass-card" style={{ cursor: 'pointer', padding: '16px 18px' }} onClick={() => onNavigate('billing')}>
          <div style={{ fontSize: '0.72rem', textTransform: 'uppercase', letterSpacing: '0.06em', color: 'var(--text-muted)', fontWeight: 600 }}>
            {isArabic ? 'الباقة الحالية' : 'Current Plan'}
          </div>
          <div style={{ fontSize: '1.25rem', fontWeight: 700, marginTop: '6px', color: 'var(--text-primary)' }}>
            {details ? details.plan_name : '—'}
          </div>
          <div style={{ marginTop: '4px', fontSize: '0.76rem', color: details?.subscription_status === 'active' ? 'var(--success)' : 'var(--text-muted)', fontWeight: 600 }}>
            {details ? (details.subscription_status === 'active' ? (isArabic ? 'نشط' : 'Active') : (isArabic ? 'غير نشط' : 'Inactive')) : '—'}
          </div>
        </div>

        <div className="glass-card" style={{ cursor: 'pointer', padding: '16px 18px' }} onClick={() => onNavigate('projects', { tab: 'qto' })}>
          <div style={{ fontSize: '0.72rem', textTransform: 'uppercase', letterSpacing: '0.06em', color: 'var(--text-muted)', fontWeight: 600 }}>
            {isArabic ? 'مشاريع حصر الكميات' : 'QTO Projects'}
          </div>
          <div className="mono" style={{ fontSize: '1.35rem', fontWeight: 700, marginTop: '6px' }}>
            {details ? details.usage.projects : '—'}
          </div>
          {details && details.extra_projects > 0 && (
            <div className="mono" style={{ color: 'var(--primary)', fontSize: '0.74rem', marginTop: '4px' }}>
              +{details.extra_projects} {isArabic ? 'إضافي' : 'add-ons'}
            </div>
          )}
        </div>

        <div className="glass-card" style={{ cursor: 'pointer', padding: '16px 18px' }} onClick={() => onNavigate('projects', { tab: 'programme' })}>
          <div style={{ fontSize: '0.72rem', textTransform: 'uppercase', letterSpacing: '0.06em', color: 'var(--text-muted)', fontWeight: 600 }}>
            {isArabic ? 'البرامج الزمنية' : 'Work Programmes'}
          </div>
          <div className="mono" style={{ fontSize: '1.35rem', fontWeight: 700, marginTop: '6px' }}>
            {programmeAccess ? programmeAccess.projects : '—'}
          </div>
          {programmeAccess && programmeAccess.credits > 0 && (
            <div className="mono" style={{ color: 'var(--success)', fontSize: '0.74rem', marginTop: '4px' }}>
              +{programmeAccess.credits} {isArabic ? 'إضافي' : 'add-ons'}
            </div>
          )}
        </div>

        <div className="glass-card" style={{ cursor: 'pointer', padding: '16px 18px' }} onClick={() => onNavigate('projects', { tab: 'cashflow' })}>
          <div style={{ fontSize: '0.72rem', textTransform: 'uppercase', letterSpacing: '0.06em', color: 'var(--text-muted)', fontWeight: 600 }}>
            {isArabic ? 'التدفقات النقدية' : 'Cash Flows'}
          </div>
          <div className="mono" style={{ fontSize: '1.35rem', fontWeight: 700, marginTop: '6px' }}>
            {cashflowAccess ? cashflowAccess.projects : '—'}
          </div>
          {cashflowAccess && cashflowAccess.credits > 0 && (
            <div className="mono" style={{ color: 'var(--accent)', fontSize: '0.74rem', marginTop: '4px' }}>
              +{cashflowAccess.credits} {isArabic ? 'إضافي' : 'add-ons'}
            </div>
          )}
        </div>
      </div>

      {/* Engineering Modules Grid */}
      <div style={{ marginBottom: '32px' }}>
        <div className="eyebrow-label" style={{ marginBottom: '6px' }}>
          {isArabic ? 'أدوات النظام' : 'ENGINEERING TOOLS'}
        </div>
        <h3 style={{ fontSize: '1.2rem', fontWeight: 700, marginBottom: '16px' }}>
          {isArabic ? 'بدء مشروع جديد' : 'Start a New Project'}
        </h3>

        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(310px, 1fr))', gap: '18px' }}>
          {toolCards.map((t) => {
            const Icon = t.icon;
            const atLimit = !isAdmin && t.ready && t.limit > 0 && t.used >= t.limit;
            return (
              <div
                key={t.key}
                className="glass-card"
                style={{
                  display: 'flex',
                  flexDirection: 'column',
                  justifyContent: 'space-between',
                  padding: '22px',
                  borderTop: `2px solid ${t.accent}`,
                  gap: '16px'
                }}
              >
                <div>
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '14px' }}>
                    <div style={{
                      width: '34px',
                      height: '34px',
                      borderRadius: '6px',
                      backgroundColor: 'var(--bg-elevated)',
                      border: '1px solid var(--border-color)',
                      color: t.accent,
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'center'
                    }}>
                      <Icon size={17} />
                    </div>
                    <span className="mono" style={{ fontSize: '0.72rem', color: 'var(--text-muted)' }}>
                      MODULE {t.code}
                    </span>
                  </div>
                  <h4 style={{ fontSize: '1.04rem', fontWeight: 700, marginBottom: '6px' }}>{t.title}</h4>
                  <p style={{ fontSize: '0.84rem', color: 'var(--text-secondary)', lineHeight: 1.55, margin: 0 }}>{t.desc}</p>
                </div>

                <div>
                  <div style={{ borderTop: '1px solid var(--border-color)', paddingTop: '12px', marginBottom: '14px' }}>
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', fontSize: '0.8rem', marginBottom: '6px' }}>
                      <span style={{ color: 'var(--text-muted)' }}>
                        {isArabic ? 'الاستخدام:' : 'Usage'}
                      </span>
                      <span className="mono" style={{ fontWeight: 600, color: 'var(--text-primary)' }}>
                        {isAdmin ? (isArabic ? 'غير محدود' : 'Unlimited') : (t.ready ? `${t.used} / ${t.limit}` : '—')}
                      </span>
                    </div>
                    {!isAdmin && t.ready && (
                      <div style={{ width: '100%', height: '4px', backgroundColor: 'var(--bg-elevated)', borderRadius: '2px', overflow: 'hidden' }}>
                        <div style={{
                          width: `${Math.min(100, ((t.used || 0) / Math.max(1, t.limit || 1)) * 100)}%`,
                          height: '100%',
                          backgroundColor: atLimit ? 'var(--error)' : t.accent,
                          transition: 'width 0.3s ease'
                        }} />
                      </div>
                    )}
                  </div>

                  {!isAdmin && t.ready && t.planTier === 0 && !t.canCreate ? (
                    <button
                      onClick={() => handleCheckout(2, t.key)}
                      className="btn btn-success"
                      style={{ width: '100%', flexDirection: 'column', gap: '2px', padding: '10px 14px' }}
                    >
                      <span>{isArabic ? 'اشترك في باقة' : 'Subscribe to a Plan'}</span>
                      <span style={{ fontSize: '0.72rem', fontWeight: 400, opacity: 0.9 }}>
                        {isArabic ? 'من 120 درهم شهرياً — 3 مشاريع' : 'From 120 AED / month — 3 projects'}
                      </span>
                    </button>
                  ) : (!isAdmin && t.ready && t.canCreate === false) ? (
                    <div style={{
                      padding: '10px 12px',
                      border: '1px solid var(--error)',
                      borderRadius: '6px',
                      color: 'var(--error)',
                      fontSize: '0.82rem',
                      display: 'flex',
                      alignItems: 'center',
                      gap: '8px'
                    }}>
                      <AlertTriangle size={15} />
                      <span>{isArabic ? 'تم الوصول للحد الشهري. أضف مشروعاً أو رقّ الباقة.' : 'Monthly limit reached. Add a project or upgrade.'}</span>
                    </div>
                  ) : (
                    <form onSubmit={t.onSubmit} style={{ display: 'flex', gap: '8px' }}>
                      <input
                        type="text"
                        className="form-input"
                        style={{ flex: 1, minWidth: 0, fontSize: '0.84rem', padding: '8px 10px' }}
                        placeholder={isArabic ? 'اسم المشروع...' : 'Project name...'}
                        value={t.projName}
                        onChange={e => t.setProjName(e.target.value)}
                        disabled={t.submitting}
                      />
                      <button
                        type="submit"
                        className="btn btn-primary"
                        style={{ padding: '8px 14px', fontSize: '0.84rem', whiteSpace: 'nowrap' }}
                        disabled={t.submitting || !t.projName.trim()}
                      >
                        {t.submitting ? (isArabic ? 'جاري...' : 'Starting...') : (isArabic ? 'بدء' : 'Start')}
                        {!t.submitting && <StartIcon size={14} />}
                      </button>
                    </form>
                  )}

                  {!isAdmin && t.ready && t.planTier !== 0 && (
                    <button
                      type="button"
                      onClick={() => handleCheckout('addon', t.key)}
                      className="btn btn-secondary"
                      style={{ width: '100%', justifyContent: 'space-between', marginTop: '10px', padding: '8px 12px', fontSize: '0.8rem' }}
                    >
                      <span style={{ display: 'inline-flex', alignItems: 'center', gap: '6px', color: 'var(--success)' }}>
                        <Plus size={14} />
                        {isArabic ? 'إضافة مشروع إضافي' : 'Add Extra Project'}
                      </span>
                      <span className="mono" style={{ color: 'var(--text-secondary)', fontSize: '0.76rem' }}>
                        {isArabic ? '50 درهم' : '50 AED'}
                      </span>
                    </button>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      </div>

      {/* Engineering Governance Note */}
      <div className="glass-panel" style={{
        padding: '16px 20px',
        borderLeft: isArabic ? '1px solid var(--border-color)' : '3px solid var(--warning)',
        borderRight: isArabic ? '3px solid var(--warning)' : '1px solid var(--border-color)',
        display: 'flex',
        alignItems: 'flex-start',
        gap: '12px'
      }}>
        <AlertTriangle size={18} style={{ color: 'var(--warning)', marginTop: '2px', flexShrink: 0 }} />
        <div style={{ fontSize: '0.84rem', color: 'var(--text-secondary)', lineHeight: 1.6 }}>
          <div style={{ fontWeight: 700, color: 'var(--text-primary)', marginBottom: '4px' }}>
            {isArabic ? 'ملاحظة هندسية للمراجعة' : 'Engineering Review Notice'}
          </div>
          <div>
            1. {isArabic
              ? 'صُممت المنصة لتسريع الحصر والتخطيط؛ وتبقى مراجعة مهندس الكميات خطوة أساسية قبل اعتماد مستندات المناقصة.'
              : 'The platform accelerates takeoff and planning; engineer verification in Step 4 remains essential prior to tender submission.'}
          </div>
          <div>
            2. {isArabic
              ? 'تعتمد دقة المخرجات مباشرة على وضوح المخططات المرفوعة ودقة تصنيف كل لوحة.'
              : 'Output accuracy depends directly on drawing legibility and accurate sheet classification.'}
          </div>
        </div>
      </div>
    </div>
  );
}
