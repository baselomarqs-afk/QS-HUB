import { Play, Layers, Ruler, DoorOpen, ShieldCheck } from 'lucide-react';

export default function ExtractStep({
  loading,
  isArabic,
  handleRunExtraction
}) {
  const stages = isArabic
    ? [
        { icon: Layers, title: 'الجداول الإنشائية', desc: 'القواعد، الميدات، الأعمدة، البلاطات والكمرات' },
        { icon: Ruler, title: 'الأبعاد والمساحات المعمارية', desc: 'مساحات الأدوار، المحيط، الجدران الداخلية والارتفاعات' },
        { icon: DoorOpen, title: 'جداول الأبواب والشبابيك', desc: 'قراءة المقاسات وعدّ الرموز على المساقط الأفقية' },
        { icon: ShieldCheck, title: 'التدقيق الهندسي المتقاطع', desc: 'مطابقة البصمة الإنشائية مع المعمارية وتمييز البنود للمراجعة' }
      ]
    : [
        { icon: Layers, title: 'Structural Schedules', desc: 'Footings, tie beams, columns, suspended slabs & framing beams' },
        { icon: Ruler, title: 'Architectural Geometry', desc: 'Floor plates, perimeters, partition walls, wet zones & heights' },
        { icon: DoorOpen, title: 'Openings Reconciliation', desc: 'Door & window schedule dimensions cross-checked against floor plans' },
        { icon: ShieldCheck, title: 'Cross-Sheet Audit', desc: 'Footprint & schedule consistency verification with review flags' }
      ];

  return (
    <div className="glass-panel" style={{ padding: '28px', maxWidth: '720px', margin: '0 auto', textAlign: isArabic ? 'right' : 'left' }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', flexWrap: 'wrap', gap: '12px', paddingBottom: '18px', borderBottom: '1px solid var(--border-color)', marginBottom: '20px' }}>
        <div>
          <div className="eyebrow-label" style={{ marginBottom: '6px' }}>
            {isArabic ? 'الخطوة 03 / الاستخراج الآلي' : 'STEP 03 / AUTOMATED TAKEOFF'}
          </div>
          <h3 style={{ fontSize: '1.2rem', fontWeight: 700, margin: 0 }}>
            {isArabic ? 'استخراج الكميات والمقاسات من اللوحات' : 'Quantity & Dimension Extraction'}
          </h3>
        </div>
      </div>

      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(260px, 1fr))', gap: '12px', marginBottom: '24px' }}>
        {stages.map((st, idx) => {
          const Icon = st.icon;
          return (
            <div key={idx} style={{
              padding: '14px',
              borderRadius: '6px',
              border: '1px solid var(--border-color)',
              backgroundColor: 'var(--bg-primary)',
              display: 'flex',
              alignItems: 'flex-start',
              gap: '10px'
            }}>
              <Icon size={16} style={{ color: 'var(--text-secondary)', marginTop: '2px', flexShrink: 0 }} />
              <div>
                <div style={{ fontSize: '0.85rem', fontWeight: 600, color: 'var(--text-primary)', marginBottom: '2px' }}>{st.title}</div>
                <div style={{ fontSize: '0.78rem', color: 'var(--text-secondary)', lineHeight: 1.45 }}>{st.desc}</div>
              </div>
            </div>
          );
        })}
      </div>

      {loading ? (
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'center', gap: '12px', padding: '16px', borderRadius: '6px', border: '1px solid var(--border-color)', backgroundColor: 'var(--bg-primary)' }}>
          <div className="spin-anim" style={{ width: '18px', height: '18px', border: '2px solid var(--border-strong)', borderTopColor: 'var(--primary)', borderRadius: '50%' }} />
          <span style={{ fontSize: '0.88rem', fontWeight: 600, color: 'var(--text-primary)' }}>
            {isArabic ? 'جاري قراءة اللوحات واستخراج الجداول الهندسية...' : 'Reading classified sheets and extracting schedule data...'}
          </span>
        </div>
      ) : (
        <div style={{ display: 'flex', justifyContent: 'flex-end' }}>
          <button className="btn btn-primary" onClick={handleRunExtraction} style={{ padding: '10px 22px', fontSize: '0.9rem' }}>
            <Play size={15} />
            {isArabic ? 'بدء استخراج الكميات' : 'Run Quantity Extraction'}
          </button>
        </div>
      )}
    </div>
  );
}
