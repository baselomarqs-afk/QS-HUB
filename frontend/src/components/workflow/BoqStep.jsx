import { useState } from 'react';
import { AlertTriangle, FileSpreadsheet, FileText, History, RotateCcw, CheckCircle2 } from 'lucide-react';

export default function BoqStep({
  currentStep,
  boqMeta,
  boqItems,
  boqRevisions = [],
  onRestoreRevision,
  handlePriceChange,
  handleQtyChange,
  handleSaveReview,
  setCurrentStep,
  downloadExcel,
  downloadPDF,
  onNavigate,
  isArabic
}) {
  const [showRevisions, setShowRevisions] = useState(false);

  if (currentStep === 6) {
    return (
      <div style={{ display: 'flex', flexDirection: 'column', gap: '20px' }}>
        
        {/* Meta Alerts & Warnings */}
        {(boqMeta.needs_input?.length > 0 || boqMeta.estimates?.length > 0) && (
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '20px' }}>
            {boqMeta.needs_input?.length > 0 && (
              <div style={{ padding: '15px 20px', backgroundColor: 'rgba(239, 68, 68, 0.05)', borderLeft: isArabic ? 'none' : '4px solid var(--error)', borderRight: isArabic ? '4px solid var(--error)' : 'none', borderRadius: '8px' }}>
                <h5 style={{ fontWeight: 700, color: 'var(--error)', marginBottom: '8px', display: 'flex', alignItems: 'center', gap: '8px' }}>
                  <AlertTriangle size={16} />
                  {isArabic ? 'قيم مفقودة تتطلب مراجعة بشرية:' : 'Missing drawing values (needs verification):'}
                </h5>
                <ul style={{ fontSize: '0.85rem', color: 'var(--text-secondary)', paddingLeft: '20px', paddingRight: '20px' }}>
                  {boqMeta.needs_input.map((item, i) => <li key={i}>{item}</li>)}
                </ul>
              </div>
            )}
            {boqMeta.estimates?.length > 0 && (
              <div style={{ padding: '15px 20px', backgroundColor: 'rgba(245, 158, 11, 0.05)', borderLeft: isArabic ? 'none' : '4px solid var(--warning)', borderRight: isArabic ? '4px solid var(--warning)' : 'none', borderRadius: '8px' }}>
                <h5 style={{ fontWeight: 700, color: 'var(--warning)', marginBottom: '8px', display: 'flex', alignItems: 'center', gap: '8px' }}>
                  <AlertTriangle size={16} />
                  {isArabic ? 'تنبيه: قيم تم تقديرها تلقائياً:' : 'Automatically estimated averages:'}
                </h5>
                <ul style={{ fontSize: '0.85rem', color: 'var(--text-secondary)', paddingLeft: '20px', paddingRight: '20px' }}>
                  {boqMeta.estimates.map((item, i) => <li key={i}>{item}</li>)}
                </ul>
              </div>
            )}
          </div>
        )}

        {/* BOQ Table Sheet */}
        <div className="glass-panel" style={{ padding: '25px' }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '16px', flexWrap: 'wrap', gap: '10px' }}>
            <h3 style={{ fontSize: '1.25rem', fontWeight: 800, margin: 0 }}>
              {isArabic ? '6. مراجعة وتعديل الكميات (كل القيم قابلة للتعديل اليدوي)' : '6. Review & Edit Quantities (every value is editable)'}
            </h3>
            {boqRevisions.length > 0 && (
              <button
                type="button"
                className="btn btn-secondary"
                onClick={() => setShowRevisions(prev => !prev)}
                style={{ display: 'flex', alignItems: 'center', gap: '6px', padding: '7px 14px', fontSize: '0.85rem' }}
              >
                <History size={15} />
                {isArabic ? `إصدارات جدول الكميات (${boqRevisions.length})` : `BOQ Revisions (${boqRevisions.length})`}
              </button>
            )}
          </div>

          {showRevisions && boqRevisions.length > 0 && (
            <div style={{ marginBottom: '18px', padding: '14px', borderRadius: '10px', backgroundColor: 'rgba(59,130,246,0.06)', border: '1px solid var(--border-color)' }}>
              <div style={{ fontWeight: 700, fontSize: '0.88rem', marginBottom: '10px', color: 'var(--text-primary)' }}>
                {isArabic ? 'سجل نسخ جدول الكميات (Rev 0, Rev 1...)' : 'Saved BOQ Revisions History'}
              </div>
              <div style={{ display: 'flex', flexDirection: 'column', gap: '8px', maxHeight: '200px', overflowY: 'auto' }}>
                {boqRevisions.map((rev) => (
                  <div key={rev.id} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '12px', padding: '8px 12px', borderRadius: '8px', background: 'var(--bg-primary)', border: '1px solid var(--border-color)', fontSize: '0.84rem' }}>
                    <div>
                      <strong>Rev {rev.rev_no}</strong> — {rev.label}{' '}
                      <span style={{ color: 'var(--text-muted)' }}>
                        ({rev.item_count} {isArabic ? 'بند' : 'items'} • AED {Number(rev.grand_total || 0).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })})
                      </span>
                    </div>
                    {onRestoreRevision && (
                      <button
                        type="button"
                        className="btn btn-secondary"
                        onClick={() => onRestoreRevision(rev.id)}
                        style={{ display: 'flex', alignItems: 'center', gap: '5px', padding: '4px 10px', fontSize: '0.8rem' }}
                      >
                        <RotateCcw size={13} />
                        {isArabic ? 'استعادة' : 'Restore'}
                      </button>
                    )}
                  </div>
                ))}
              </div>
            </div>
          )}

          <div className="premium-table-container" style={{ maxHeight: '550px', overflowY: 'auto' }}>
            <table className="premium-table">
              <thead>
                <tr>
                  <th style={{ width: '6%' }}>#</th>
                  <th style={{ width: '30%' }}>{isArabic ? 'البيان بالإنجليزية' : 'Description (English)'}</th>
                  <th style={{ width: '20%' }}>{isArabic ? 'البيان بالعربية' : 'البيان (العربية)'}</th>
                  <th style={{ width: '8%' }}>{isArabic ? 'الوحدة' : 'Unit'}</th>
                  <th style={{ width: '12%' }}>{isArabic ? 'الكمية (للتعديل)' : 'Qty (edit)'}</th>
                  <th style={{ width: '12%' }}>{isArabic ? 'السعر (للتعديل)' : 'Price (edit)'}</th>
                  <th style={{ width: '12%' }}>{isArabic ? 'الإجمالي' : 'Total'}</th>
                </tr>
              </thead>
              <tbody>
                {boqItems.map((item, idx) => {
                  if (item._is_header) {
                    return (
                      <tr key={idx} className="header-row">
                        <td colSpan={7}>{item["Description (English)"]}</td>
                      </tr>
                    );
                  }
                  return (
                    <tr key={idx}>
                      <td className="mono" style={{ fontSize: '0.78rem', color: 'var(--text-muted)', whiteSpace: 'nowrap' }}>{item["#"]}</td>
                      <td style={{ fontWeight: 500 }}>{item["Description (English)"]}</td>
                      <td style={{ textAlign: 'right', color: 'var(--text-secondary)' }}>{item["البيان"] || item["الوصف"] || ""}</td>
                      <td className="mono" style={{ fontSize: '0.8rem', color: 'var(--text-secondary)', textAlign: 'center' }}>{item["Unit"]}</td>
                      <td style={item.has_error ? { backgroundColor: 'rgba(185, 28, 28, 0.08)' } : {}}>
                        <input
                          type="number"
                          step="0.01"
                          className="form-input mono"
                          value={item.has_error ? '' : (item["Quantity"] ?? '')}
                          onChange={(e) => handleQtyChange(idx, e.target.value)}
                          placeholder={item.has_error ? 'Err' : '0.00'}
                          style={{
                            width: '100%',
                            padding: '5px 8px',
                            fontSize: '0.84rem',
                            fontWeight: 500,
                            textAlign: 'right',
                            color: item.has_error ? 'var(--error)' : 'var(--text-primary)'
                          }}
                        />
                      </td>
                      <td>
                        <input
                          type="number"
                          step="0.01"
                          className="form-input mono"
                          value={item["Unit Price"] ?? ''}
                          onChange={(e) => handlePriceChange(idx, e.target.value)}
                          placeholder="0.00"
                          style={{ width: '100%', padding: '5px 8px', fontSize: '0.84rem', fontWeight: 500, textAlign: 'right' }}
                        />
                      </td>
                      <td className="mono" style={{ fontWeight: 600, color: 'var(--text-primary)', textAlign: 'right', whiteSpace: 'nowrap' }}>
                        {((parseFloat(item["Quantity"]) || 0) * (parseFloat(item["Unit Price"]) || 0)).toFixed(2)}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>

          <div style={{ marginTop: '25px', display: 'flex', justifyContent: 'flex-end', gap: '15px' }}>
            <button className="btn btn-secondary" onClick={() => setCurrentStep(5)}>
              {isArabic ? 'السابق' : 'Back'}
            </button>
            <button className="btn btn-success" onClick={handleSaveReview}>
              {isArabic ? 'حفظ وتأكيد مسودة جدول الكميات' : 'Confirm Quantities & Open Exports'}
            </button>
          </div>
        </div>
      </div>
    );
  }

  if (currentStep === 8) {
    return (
      <div className="glass-panel" style={{ padding: '32px', maxWidth: '640px', margin: '0 auto', textAlign: isArabic ? 'right' : 'left' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: '12px', paddingBottom: '18px', borderBottom: '1px solid var(--border-color)', marginBottom: '20px' }}>
          <div style={{
            width: '40px',
            height: '40px',
            borderRadius: '6px',
            backgroundColor: 'var(--success-glow)',
            color: 'var(--success)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            flexShrink: 0
          }}>
            <CheckCircle2 size={22} />
          </div>
          <div>
            <div className="eyebrow-label">{isArabic ? 'الخطوة 07 / التصدير' : 'STEP 07 / EXPORT READY'}</div>
            <h3 style={{ fontSize: '1.2rem', fontWeight: 700, margin: '2px 0 0' }}>
              {isArabic ? 'اكتمل حصر كميات المشروع' : 'Project Quantity Takeoff Complete'}
            </h3>
          </div>
        </div>

        <p style={{ color: 'var(--text-secondary)', fontSize: '0.88rem', lineHeight: 1.6, marginBottom: '24px' }}>
          {isArabic
            ? 'يمكنك الآن تحميل ملف Excel المتكامل (متضمناً جدول الكميات وورقة الحسابات بالمعادلات الحية وجداول الفتحات) أو تقرير PDF.'
            : 'Download the itemized Excel workbook (including BOQ, live-formula Calculation Backup, and Openings Schedules) or the formatted PDF report.'}
        </p>

        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '12px', marginBottom: '16px' }}>
          <button className="btn btn-success" onClick={downloadExcel} style={{ padding: '14px 18px', gap: '10px' }}>
            <FileSpreadsheet size={18} />
            <span>{isArabic ? 'تحميل Excel (BOQ)' : 'Download Excel Workbook'}</span>
          </button>

          <button className="btn btn-primary" onClick={downloadPDF} style={{ padding: '14px 18px', gap: '10px' }}>
            <FileText size={18} />
            <span>{isArabic ? 'تحميل تقرير PDF' : 'Download PDF Report'}</span>
          </button>
        </div>

        <button className="btn btn-secondary" onClick={() => onNavigate('dashboard')} style={{ width: '100%' }}>
          {isArabic ? 'العودة إلى لوحة التحكم' : 'Return to Dashboard'}
        </button>
      </div>
    );
  }

  return null;
}
