import React from 'react';
import { Trash2, Plus, Info, AlertTriangle, Eye } from 'lucide-react';
import AuthImage from '../AuthImage';

const _toMeters = (row, meterKeys, mmKeys) => {
  for (const k of meterKeys) {
    if (row[k] !== undefined && row[k] !== null && row[k] !== '') {
      const val = parseFloat(row[k]);
      if (!Number.isNaN(val)) return val;
    }
  }
  for (const k of mmKeys) {
    if (row[k] !== undefined && row[k] !== null && row[k] !== '') {
      const val = parseFloat(row[k]);
      if (!Number.isNaN(val)) return Number((val / 1000).toFixed(3));
    }
  }
  return 0;
};

const _normalizeFootingRow = (row) => ({
  ...row,
  type: row.type || row.mark || '',
  length: _toMeters(row, ['length', 'length_m'], ['long_mm', 'length_mm']),
  width: _toMeters(row, ['width', 'width_m'], ['short_mm', 'width_mm']),
  depth: _toMeters(row, ['depth', 'depth_m'], ['depth_mm']),
  count: parseInt(row.count ?? row.qty ?? row.quantity ?? 1, 10) || 0,
});

const _normalizeColumnRow = (row) => ({
  ...row,
  type: row.type || row.mark || '',
  length: _toMeters(row, ['length', 'length_m'], ['depth_mm', 'long_mm', 'length_mm']),
  width: _toMeters(row, ['width', 'width_m'], ['width_mm', 'short_mm']),
  count: parseInt(row.count ?? row.count_gf ?? row.count_1f ?? row.count_2f ?? row.count_roof ?? 1, 10) || 0,
  _countDirty: false,
});

const ScheduleTableEditorModal = ({ isArabic, schedules, onSave, onClose }) => {
  const [footings, setFootings] = React.useState(() =>
    (schedules?.foundation?.footings || []).map(_normalizeFootingRow)
  );
  const [columns, setColumns] = React.useState(() => {
    const rawCols = schedules?.column_schedule?.columns?.length
      ? schedules.column_schedule.columns
      : (schedules?.superstructure?.columns || []);
    return rawCols.map(_normalizeColumnRow);
  });

  const handleUpdate = (state, setter, index, field, val) => {
    const updated = [...state];
    const nextRow = { ...updated[index], [field]: val };
    if (field === 'count') {
      nextRow._countDirty = true;
    }
    updated[index] = nextRow;
    setter(updated);
  };

  const handleRemove = (state, setter, index) => {
    setter(state.filter((_, i) => i !== index));
  };

  const handleAdd = (setter, state, defaultPrefix, withDepth = false) => {
    const baseRow = {
      type: `${defaultPrefix}${state.length + 1}`,
      length: 1.0,
      width: 1.0,
      count: 1,
      _countDirty: true,
    };
    if (withDepth) baseRow.depth = 0.5;
    setter([...state, baseRow]);
  };

  const handleSave = () => {
    const cleanFootings = footings.map((row) => {
      const next = { ...row };
      delete next._countDirty;
      delete next.long_mm;
      delete next.length_mm;
      delete next.short_mm;
      delete next.width_mm;
      delete next.depth_mm;
      const len = parseFloat(next.length) || 0;
      const wid = parseFloat(next.width) || 0;
      const dep = parseFloat(next.depth) || 0;
      const cnt = parseInt(next.count, 10) || 0;
      return {
        ...next,
        type: next.type || '',
        mark: next.type || next.mark || '',
        length: len,
        length_m: len,
        width: wid,
        width_m: wid,
        depth: dep,
        depth_m: dep,
        count: cnt,
      };
    });

    const cleanColumns = columns.map((row) => {
      const next = { ...row };
      const countDirty = Boolean(next._countDirty);
      delete next._countDirty;
      delete next.depth_mm;
      delete next.long_mm;
      delete next.length_mm;
      delete next.width_mm;
      delete next.short_mm;
      if (countDirty) {
        delete next.count_gf;
        delete next.count_1f;
        delete next.count_2f;
        delete next.count_roof;
      }
      const len = parseFloat(next.length) || 0;
      const wid = parseFloat(next.width) || 0;
      const cnt = parseInt(next.count, 10) || 0;
      return {
        ...next,
        type: next.type || '',
        mark: next.type || next.mark || '',
        length: len,
        length_m: len,
        width: wid,
        width_m: wid,
        count: cnt,
      };
    });

    onSave({
      ...schedules,
      foundation: { ...(schedules?.foundation || {}), footings: cleanFootings },
      column_schedule: { ...(schedules?.column_schedule || {}), columns: cleanColumns },
      superstructure: { ...(schedules?.superstructure || {}), columns: cleanColumns },
    });
  };

  const renderTable = (title, state, setter, prefix, withDepth = false) => (
    <div style={{ marginBottom: '25px', backgroundColor: '#1e293b', padding: '15px', borderRadius: '8px' }}>
      <h4 style={{ color: 'white', marginTop: 0, marginBottom: '10px', display: 'flex', justifyContent: 'space-between' }}>
        {title}
        <button type="button" onClick={() => handleAdd(setter, state, prefix, withDepth)} style={{ background: '#3b82f6', color: 'white', border: 'none', padding: '4px 10px', borderRadius: '4px', cursor: 'pointer', fontSize: '0.8rem', display: 'flex', alignItems: 'center', gap: '4px' }}>
          <Plus size={14} /> {isArabic ? 'إضافة صف' : 'Add Row'}
        </button>
      </h4>
      {state.length === 0 ? (
        <p style={{ color: '#94a3b8', fontSize: '0.85rem' }}>{isArabic ? 'لا توجد بيانات مستخرجة.' : 'No data extracted.'}</p>
      ) : (
        <table style={{ width: '100%', borderCollapse: 'collapse', color: 'white', fontSize: '0.85rem', textAlign: 'left' }}>
          <thead>
            <tr style={{ borderBottom: '1px solid #334155' }}>
              <th style={{ padding: '8px 4px' }}>{isArabic ? 'النوع' : 'Type'}</th>
              <th style={{ padding: '8px 4px' }}>{isArabic ? 'الطول (م)' : 'Length (m)'}</th>
              <th style={{ padding: '8px 4px' }}>{isArabic ? 'العرض (م)' : 'Width (m)'}</th>
              {withDepth && <th style={{ padding: '8px 4px' }}>{isArabic ? 'العمق (م)' : 'Depth (m)'}</th>}
              <th style={{ padding: '8px 4px' }}>{isArabic ? 'العدد' : 'Count'}</th>
              <th style={{ padding: '8px 4px' }}></th>
            </tr>
          </thead>
          <tbody>
            {state.map((row, i) => (
              <tr key={i} style={{ borderBottom: '1px solid #334155' }}>
                <td style={{ padding: '6px 4px' }}>
                  <input type="text" value={row.type || ''} onChange={(e) => handleUpdate(state, setter, i, 'type', e.target.value)} style={{ width: '100%', background: '#0f172a', border: '1px solid #334155', color: 'white', padding: '4px', borderRadius: '4px' }} />
                </td>
                <td style={{ padding: '6px 4px' }}>
                  <input type="number" step="0.01" value={row.length ?? ''} onChange={(e) => handleUpdate(state, setter, i, 'length', parseFloat(e.target.value) || 0)} style={{ width: '100%', background: '#0f172a', border: '1px solid #334155', color: 'white', padding: '4px', borderRadius: '4px' }} />
                </td>
                <td style={{ padding: '6px 4px' }}>
                  <input type="number" step="0.01" value={row.width ?? ''} onChange={(e) => handleUpdate(state, setter, i, 'width', parseFloat(e.target.value) || 0)} style={{ width: '100%', background: '#0f172a', border: '1px solid #334155', color: 'white', padding: '4px', borderRadius: '4px' }} />
                </td>
                {withDepth && (
                  <td style={{ padding: '6px 4px' }}>
                    <input type="number" step="0.01" value={row.depth ?? ''} onChange={(e) => handleUpdate(state, setter, i, 'depth', parseFloat(e.target.value) || 0)} style={{ width: '100%', background: '#0f172a', border: '1px solid #334155', color: 'white', padding: '4px', borderRadius: '4px' }} />
                  </td>
                )}
                <td style={{ padding: '6px 4px' }}>
                  <input type="number" value={row.count ?? ''} onChange={(e) => handleUpdate(state, setter, i, 'count', parseInt(e.target.value, 10) || 0)} style={{ width: '100%', background: '#0f172a', border: '1px solid #334155', color: 'white', padding: '4px', borderRadius: '4px' }} />
                </td>
                <td style={{ padding: '6px 4px', textAlign: 'center' }}>
                  <button type="button" onClick={() => handleRemove(state, setter, i)} style={{ background: 'none', border: 'none', color: '#ef4444', cursor: 'pointer' }} title={isArabic ? 'حذف' : 'Remove'}>
                    <Trash2 size={16} />
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );

  return (
    <div style={{ position: 'fixed', top: 0, left: 0, right: 0, bottom: 0, backgroundColor: 'rgba(0,0,0,0.7)', zIndex: 9999, display: 'flex', alignItems: 'center', justifyContent: 'center', padding: '20px' }}>
      <div style={{ background: 'var(--bg-primary)', padding: '25px', borderRadius: '12px', width: '100%', maxWidth: '800px', maxHeight: '90vh', display: 'flex', flexDirection: 'column', boxShadow: '0 10px 25px rgba(0,0,0,0.5)' }}>
        <h3 style={{ marginTop: 0, marginBottom: '15px', display: 'flex', justifyContent: 'space-between' }}>
          <span>{isArabic ? 'محرر الجداول الهندسية' : 'Engineering Schedules Editor'}</span>
          <button type="button" onClick={onClose} style={{ background: 'none', border: 'none', fontSize: '1.2rem', cursor: 'pointer', color: 'var(--text-secondary)' }}>&times;</button>
        </h3>
        <p style={{ fontSize: '0.85rem', color: 'var(--text-secondary)', marginBottom: '15px' }}>
          {isArabic 
            ? 'يمكنك هنا مراجعة وإضافة وتعديل بيانات القواعد والأعمدة يدوياً.' 
            : 'Review, add, or edit footings and columns data directly from the schedules.'}
        </p>
        
        <div style={{ flex: 1, overflowY: 'auto', paddingRight: '10px' }}>
          {renderTable(isArabic ? 'جدول القواعد (Footings)' : 'Footings Schedule', footings, setFootings, 'F', true)}
          {renderTable(isArabic ? 'جدول الأعمدة (Columns)' : 'Columns Schedule', columns, setColumns, 'C', false)}
        </div>

        <div style={{ display: 'flex', justifyContent: 'flex-end', gap: '10px', marginTop: '20px' }}>
          <button type="button" onClick={onClose} className="btn" style={{ padding: '8px 16px', background: 'transparent', border: '1px solid var(--border-color)' }}>
            {isArabic ? 'إلغاء' : 'Cancel'}
          </button>
          <button type="button" onClick={handleSave} className="btn btn-primary" style={{ padding: '8px 16px' }}>
            {isArabic ? 'حفظ الجداول' : 'Save Schedules'}
          </button>
        </div>
      </div>
    </div>
  );
};

export default function VerifyStep({
  currentStep,
  confirmedData,
  extractionResults,
  sanityWarnings,
  updateConfirmedField,
  updateOpeningField,
  renderSourceBadge,
  hasEstimates,
  acknowledgedEstimates,
  setAcknowledgedEstimates,
  handleConfirmDataSubmit,
  calcParams,
  setCalcParams,
  handleRunCalculation,
  loading,
  isArabic
}) {
  const [markupImage, setMarkupImage] = React.useState(null);
  const [showTableEditor, setShowTableEditor] = React.useState(false);

  // Fix #6: Canonical row dimension & count helpers so Confirm table & total boxes NEVER disagree
  const _rowDimM = (row, mKey, altKey, mmKey) => {
    const raw = row?.[mKey] ?? row?.[altKey];
    if (raw !== undefined && raw !== null && raw !== '' && Number(raw) > 0) {
      const v = Number(raw);
      return v > 25 ? v / 1000 : v;
    }
    const mm = Number(row?.[mmKey] ?? 0);
    return mm > 0 ? (mm > 25 ? mm / 1000 : mm) : 0;
  };
  const _rowCount = (row) => Number(row?.count ?? row?.count_in_plans ?? row?.qty ?? 0);

  const doorRows = confirmedData?.openings?.doors || [];
  const winRows = confirmedData?.openings?.windows || [];
  const tableDoorTotal = doorRows.reduce((s, d) => s + _rowCount(d), 0);
  const tableWindowArea = Number(
    winRows.reduce((s, w) => s + _rowDimM(w, 'width_m', 'width', 'width_mm') * _rowDimM(w, 'height_m', 'height', 'height_mm') * _rowCount(w), 0).toFixed(2)
  );
  const displayDoorTotal = (
    confirmedData?.openings?.totals?.user_edited_door_count || doorRows.length === 0
      ? (confirmedData?.openings?.totals?.door_count ?? '')
      : tableDoorTotal
  );
  const displayWindowArea = (
    confirmedData?.openings?.totals?.user_edited_window_area || winRows.length === 0
      ? (confirmedData?.openings?.totals?.window_area ?? '')
      : tableWindowArea
  );

  // Fix #9 & Step 4 "95% Accuracy Gate": structured field_meta confirmation checklist
  const fieldWarnings = confirmedData?.field_warnings || {};
  const fieldMeta = confirmedData?.field_meta || {};
  const needsConfirmEntries = Object.entries(fieldMeta).filter(([, m]) => Boolean(m?.needs_confirmation));
  const fieldWarnEntries = Object.entries(fieldWarnings).filter(([k, msg]) => Boolean(msg) && !fieldMeta[k]?.needs_confirmation);
  const FIELD_LABELS = {
    longest_length: isArabic ? 'أطول طول للمبنى (م)' : 'Longest Footprint Length (m)',
    longest_width: isArabic ? 'أطول عرض للمبنى (م)' : 'Longest Footprint Width (m)',
    plot_area: isArabic ? 'مساحة الأرض (م²)' : 'Plot Area (m²)',
    gf_area: isArabic ? 'مساحة الدور الأرضي (م²)' : 'Ground Floor Area (m²)',
    ext_perimeter: isArabic ? 'المحيط الخارجي (م)' : 'External Perimeter (m)',
    roof_perimeter: isArabic ? 'محيط السقف (م)' : 'Roof Perimeter (m)',
    roof_slab_area: isArabic ? 'مساحة بلاطة السقف (م²)' : 'Roof Slab Area (m²)',
    compound_length: isArabic ? 'طول السور الخارجي (م)' : 'Compound Wall Length (m)',
    total_villa_height: isArabic ? 'ارتفاع الفيلا الكلي (م)' : 'Total Villa Height (m)',
    parapet_height: isArabic ? 'ارتفاع الدروة (م)' : 'Parapet Height (m)',
    excavation_depth: isArabic ? 'عمق الحفر من منسوب الأرض (م)' : 'Excavation Depth below NGL (m)',
    neck_column_height: isArabic ? 'ارتفاع رقاب الأعمدة (م)' : 'Neck Column Height (m)',
    solid_block_height: isArabic ? 'ارتفاع الطابوق المصمت تحت الميدة (م)' : 'Sub-Grade Solid Block Height (m)',
    int_walls_20cm_m: isArabic ? 'الجدران الداخلية 20 سم (م)' : 'Internal Walls 20cm (m)',
    int_walls_10cm_m: isArabic ? 'الجدران الداخلية 10 سم (م)' : 'Internal Walls 10cm (m)',
    door_count: isArabic ? 'إجمالي عدد الأبواب' : 'Total Door Count (Nr)',
    window_area: isArabic ? 'إجمالي مساحة النوافذ (م²)' : 'Total Window Area (m²)',
  };
  const warnStyle = (fieldKey, extraFlag = false) =>
    (fieldWarnings[fieldKey] || fieldMeta[fieldKey]?.needs_confirmation || extraFlag)
      ? { borderColor: '#f59e0b', backgroundColor: 'rgba(245, 158, 11, 0.10)' }
      : {};
  const renderFieldWarnHint = (fieldKey) => {
    const msg = fieldWarnings[fieldKey] || fieldMeta[fieldKey]?.reason;
    return msg ? (
      <div style={{ fontSize: '0.73rem', color: '#d97706', marginTop: '4px', lineHeight: 1.35 }}>
        {msg}
      </div>
    ) : null;
  };

  if (currentStep === 4) {
    return (
      <div className="glass-panel" style={{ padding: '30px', maxWidth: '900px', margin: '0 auto', position: 'relative' }}>
        
        {/* Takeoff Viewer Modal */}
        {markupImage === 'show' && (
          <div style={{ position: 'fixed', top: 0, left: 0, right: 0, bottom: 0, backgroundColor: 'rgba(0,0,0,0.8)', zIndex: 9999, display: 'flex', flexDirection: 'column', alignItems: 'center', justifyContent: 'center', padding: '20px' }}>
            <div style={{ background: '#1e293b', padding: '15px', borderRadius: '8px', width: '100%', maxWidth: '1200px', maxHeight: '95vh', display: 'flex', flexDirection: 'column' }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '10px' }}>
                <h3 style={{ color: 'white', margin: 0 }}>Auto-Coloring Takeoff Viewer (OpenCV)</h3>
                <button onClick={() => setMarkupImage(null)} style={{ background: '#ef4444', color: 'white', border: 'none', padding: '8px 16px', borderRadius: '4px', cursor: 'pointer' }}>Close</button>
              </div>
              <div style={{ flex: 1, overflow: 'auto', background: '#000', borderRadius: '4px', display: 'flex', flexDirection: 'column', gap: '20px', padding: '20px' }}>
                {extractionResults && Object.keys(extractionResults).filter(k => extractionResults[k].markup_url).length > 0 ? (
                  Object.values(extractionResults).filter(res => res.markup_url).map((res, idx) => {
                    let imgUrl = res.markup_url;
                    if (imgUrl.includes('\\') || imgUrl.includes('C:')) {
                      const parts = imgUrl.split(/[\\/]/).filter(Boolean);
                      const lastTwo = parts.slice(-2);
                      imgUrl = lastTwo.length === 2 && /^\d+$/.test(lastTwo[0])
                        ? `/cache/${lastTwo[0]}/${lastTwo[1]}`
                        : `/cache/${parts[parts.length - 1]}`;
                    } else if (imgUrl.startsWith('/cache/') && imgUrl.split('/').filter(Boolean).length === 2 && res.image_url) {
                      // Heal legacy /cache/arch_page_X_markup.jpg URLs using the page's /cache/{projectId}/... prefix
                      const pParts = String(res.image_url).split('/').filter(Boolean);
                      if (pParts.length >= 3 && pParts[0] === 'cache') {
                        imgUrl = `/cache/${pParts[1]}/${imgUrl.split('/').pop()}`;
                      }
                    }
                    return (
                      <div key={idx} style={{ border: '2px solid #333', borderRadius: '8px', padding: '10px', background: '#222' }}>
                        <h4 style={{ color: '#60a5fa', margin: '0 0 10px 0' }}>{res.detected_type || 'Markup'}</h4>
                        <AuthImage src={imgUrl} alt="Takeoff Markup" isArabic={isArabic} style={{ maxWidth: '100%', objectFit: 'contain' }} />
                      </div>
                    );
                  })
                ) : <div style={{ color: 'white', textAlign: 'center', marginTop: '20px' }}>No OpenCV Markups generated for this project.</div>}
              </div>
            </div>
          </div>
        )}
        <h3 style={{ fontSize: '1.3rem', fontWeight: 800, marginBottom: '8px', display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
          <span>{isArabic ? '4. مراجعة وتأكيد المقاسات المستخرجة' : '4. Confirm & Verify Extracted Parameters'}</span>
          <button 
            type="button"
            onClick={() => setMarkupImage('show')}
            style={{ fontSize: '0.9rem', background: '#3b82f6', color: 'white', padding: '6px 12px', borderRadius: '4px', border: 'none', cursor: 'pointer', display: 'flex', alignItems: 'center', gap: '5px' }}
          >
            {isArabic ? 'عرض التلوين التلقائي' : 'View CV Takeoffs'}
          </button>
        </h3>
      <div style={{ padding: '15px 20px', backgroundColor: 'rgba(59, 130, 246, 0.1)', border: '1px solid rgba(59, 130, 246, 0.3)', borderRadius: '8px', display: 'flex', alignItems: 'flex-start', gap: '12px', marginBottom: '25px', textAlign: isArabic ? 'right' : 'left' }}>
        <div style={{ color: '#3b82f6', marginTop: '2px' }}><Info size={20} /></div>
        <div>
          <h4 style={{ fontWeight: 700, color: 'var(--text-primary)', marginBottom: '4px', fontSize: '0.95rem' }}>
            {isArabic ? 'ما المطلوب في هذه الخطوة؟' : 'What to do in this step?'}
          </h4>
          <p style={{ color: 'var(--text-secondary)', fontSize: '0.85rem', margin: 0, lineHeight: '1.5' }}>
            {isArabic 
              ? 'يرجى تدقيق القيم التي استخرجها الذكاء الاصطناعي وتعديل أي قيم غير دقيقة قبل حساب جداول الحصر النهائي. إذا كانت هناك قيم مفقودة يمكنك إضافتها يدوياً عبر محرر الجداول.'
              : 'Inspect the parameters extracted by AI. Correct any dimensions before running engineering calculations. If there are missing values, you can use the Schedules Editor to add them manually.'}
          </p>
        </div>
      </div>

        {/* Failed Extractions Warnings */}
        {extractionResults && Object.values(extractionResults).filter(res => res._ok === false).length > 0 && (
          <div style={{ backgroundColor: '#fff1f2', borderLeft: '4px solid #e11d48', padding: '15px', marginBottom: '20px', borderRadius: '4px', boxShadow: 'var(--shadow-sm)' }}>
            <h4 style={{ color: '#be123c', fontSize: '1rem', fontWeight: 700, marginBottom: '10px', display: 'flex', alignItems: 'center', gap: '8px' }}>
              {isArabic ? 'تنبيه: انخفاض جودة بعض المخططات' : 'Alert: Low Clarity on Some Pages'}
            </h4>
            <p style={{ margin: '0 0 10px 0', color: '#9f1239', fontSize: '0.9rem' }}>
              {isArabic 
                ? 'لم يتمكن الذكاء الاصطناعي من قراءة الجداول من بعض المستندات. يمكنك الآن استخدام "محرر الجداول الهندسية" بالأسفل لإدخالها يدوياً بسهولة كبديل للبرامج المعقدة.'
                : 'The AI could not clearly read the schedules from some documents. You can now use the "Schedules Editor" below to easily input them manually instead of relying on external software.'}
            </p>
            <ul style={{ margin: 0, paddingLeft: '20px', color: '#881337', fontSize: '0.9rem', fontWeight: 500 }}>
              {Object.values(extractionResults).filter(res => res._ok === false).map((res, i) => (
                <li key={i} style={{ marginBottom: '6px' }}>
                  <strong>{res.detected_type || 'Unknown'} (Page {res.page_num || '?'})</strong>: {res._error || 'Unreadable format or missing tables.'}
                </li>
              ))}
            </ul>
          </div>
        )}


        {needsConfirmEntries.length > 0 && (
          <div style={{ backgroundColor: 'rgba(245, 158, 11, 0.10)', border: '1px solid rgba(245, 158, 11, 0.35)', borderInlineStart: '4px solid #f59e0b', padding: '14px 16px', marginBottom: '18px', borderRadius: '6px' }}>
            <h4 style={{ color: '#d97706', fontSize: '0.95rem', fontWeight: 700, margin: '0 0 8px 0', display: 'flex', alignItems: 'center', gap: '8px' }}>
              <AlertTriangle size={16} style={{ flexShrink: 0 }} />
              {isArabic
                ? `قائمة التأكيد السريع (${needsConfirmEntries.length} حقول تحتاج مراجعتك قبل الحصر النهائي)`
                : `Quick Confirmation Checklist (${needsConfirmEntries.length} fields need verification)`}
            </h4>
            <ul style={{ margin: 0, paddingInlineStart: '20px', color: 'var(--text-primary)', fontSize: '0.84rem' }}>
              {needsConfirmEntries.map(([k, meta]) => (
                <li key={k} style={{ marginBottom: '4px' }}>
                  <strong>{FIELD_LABELS[k] || k}:</strong>{' '}
                  {meta.reason || (meta.confidence === 'missing'
                    ? (isArabic ? 'غير موجود في المخططات — يرجى إدخال القيمة الحقيقية.' : 'Not found in drawings — please enter the real value.')
                    : (isArabic ? 'يرجى التحقق من القيمة المستخرجة.' : 'Please verify extracted value.'))}
                  {meta.model_used && meta.confidence === 'low' && (
                    <span className="mono" style={{ marginInlineStart: '6px', fontSize: '0.72rem', color: 'var(--text-muted)' }}>
                      [{meta.model_used}]
                    </span>
                  )}
                </li>
              ))}
            </ul>
          </div>
        )}

        {fieldWarnEntries.length > 0 && (
          <div style={{ backgroundColor: 'rgba(245, 158, 11, 0.08)', borderInlineStart: '4px solid #f59e0b', padding: '12px 16px', marginBottom: '18px', borderRadius: '6px' }}>
            <h4 style={{ color: '#d97706', fontSize: '0.9rem', fontWeight: 700, margin: '0 0 6px 0', display: 'flex', alignItems: 'center', gap: '8px' }}>
              {isArabic ? 'ملاحظات إضافية من التدقيق الهندسي' : 'Additional Extraction Audit Notes'}
            </h4>
            <ul style={{ margin: 0, paddingInlineStart: '20px', color: 'var(--text-primary)', fontSize: '0.83rem' }}>
              {fieldWarnEntries.map(([k, msg]) => (
                <li key={k} style={{ marginBottom: '3px' }}>
                  <strong>{FIELD_LABELS[k] || k}:</strong> {msg}
                </li>
              ))}
            </ul>
          </div>
        )}

        {sanityWarnings && sanityWarnings.length > 0 && (
          <div style={{ backgroundColor: '#fee2e2', borderLeft: '4px solid #ef4444', padding: '15px', marginBottom: '20px', borderRadius: '4px' }}>
            <h4 style={{ color: '#b91c1c', fontSize: '1rem', fontWeight: 700, marginBottom: '10px', display: 'flex', alignItems: 'center', gap: '8px' }}>
              {isArabic ? 'تحذيرات هندسية' : 'Engineering Warnings'}
            </h4>
            <ul style={{ margin: 0, paddingLeft: '20px', color: '#991b1b', fontSize: '0.9rem' }}>
              {sanityWarnings.map((warn, i) => (
                <li key={i} style={{ marginBottom: '4px' }}>{warn}</li>
              ))}
            </ul>
          </div>
        )}

        <form onSubmit={handleConfirmDataSubmit} style={{ display: 'flex', flexDirection: 'column', gap: '20px' }}>
          {/* Form Grid */}
          <div className="grid-cols-3" style={{ gap: '15px' }}>
            <div>
              <label style={{ display: 'block', marginBottom: '6px', fontSize: '0.85rem', fontWeight: 600 }}>
                {isArabic ? 'أطول طول للمبنى (متر)' : 'Longest Footprint Length (m)'}
                {renderSourceBadge('longest_length')}
              </label>
              <input
                type="number" step="0.01" className="form-input" required
                value={confirmedData.longest_length ?? ''}
                onChange={(e) => updateConfirmedField('longest_length', parseFloat(e.target.value) || 0)}
              />
            </div>
            <div>
              <label style={{ display: 'block', marginBottom: '6px', fontSize: '0.85rem', fontWeight: 600 }}>
                {isArabic ? 'أطول عرض للمبنى (متر)' : 'Longest Footprint Width (m)'}
                {renderSourceBadge('longest_width')}
              </label>
              <input
                type="number" step="0.01" className="form-input" required
                value={confirmedData.longest_width ?? ''}
                onChange={(e) => updateConfirmedField('longest_width', parseFloat(e.target.value) || 0)}
              />
            </div>
            <div>
              <label style={{ display: 'block', marginBottom: '6px', fontSize: '0.85rem', fontWeight: 600 }}>
                {isArabic ? 'مساحة الأرض (متر مربع)' : 'Plot Area (m²)'}
                {renderSourceBadge('plot_area')}
              </label>
              <input
                type="number" step="0.01" className="form-input" required
                value={confirmedData.plot_area ?? ''}
                onChange={(e) => updateConfirmedField('plot_area', parseFloat(e.target.value) || 0)}
              />
            </div>
            <div>
              <label style={{ display: 'block', marginBottom: '6px', fontSize: '0.85rem', fontWeight: 600 }}>
                {isArabic ? 'مساحة الدور الأرضي (متر مربع)' : 'Ground Floor Built Area (m²)'}
                {renderSourceBadge('gf_area')}
              </label>
              <input
                type="number" step="0.01" className="form-input" required
                value={confirmedData.gf_area ?? ''}
                onChange={(e) => updateConfirmedField('gf_area', parseFloat(e.target.value) || 0)}
                style={warnStyle('gf_area')}
              />
              {renderFieldWarnHint('gf_area')}
            </div>
            <div>
              <label style={{ display: 'block', marginBottom: '6px', fontSize: '0.85rem', fontWeight: 600 }}>
                {isArabic ? 'ارتفاع الدور الأرضي (متر)' : 'GF Height (m)'}
                {renderSourceBadge('gf_height')}
              </label>
              <input
                type="number" step="0.01" className="form-input" required
                value={confirmedData.gf_height ?? 4.2}
                onChange={(e) => updateConfirmedField('gf_height', parseFloat(e.target.value) || 0)}
              />
            </div>
            {calcParams.num_floors >= 2 && (
            <div>
              <label style={{ display: 'block', marginBottom: '6px', fontSize: '0.85rem', fontWeight: 600 }}>
                {isArabic ? 'ارتفاع الدور الأول (متر)' : '1F Height (m)'}
                {renderSourceBadge('f1_height')}
              </label>
              <input
                type="number" step="0.01" className="form-input" required
                value={confirmedData.f1_height ?? 3.7}
                onChange={(e) => updateConfirmedField('f1_height', parseFloat(e.target.value) || 0)}
              />
            </div>
            )}
            {calcParams.num_floors >= 3 && (
            <div>
              <label style={{ display: 'block', marginBottom: '6px', fontSize: '0.85rem', fontWeight: 600 }}>
                {isArabic ? 'ارتفاع الدور الثاني (متر)' : '2F Height (m)'}
                {renderSourceBadge('f2_height')}
              </label>
              <input
                type="number" step="0.01" className="form-input" required
                value={confirmedData.f2_height ?? 3.7}
                onChange={(e) => updateConfirmedField('f2_height', parseFloat(e.target.value) || 0)}
              />
            </div>
            )}
            <div>
              <label style={{ display: 'block', marginBottom: '6px', fontSize: '0.85rem', fontWeight: 600 }}>
                {isArabic ? 'المحيط الخارجي للمبنى (متر)' : 'External Perimeter (m)'}
                {renderSourceBadge('ext_perimeter')}
              </label>
                <input
                type="number" step="0.01" className="form-input" required
                value={confirmedData.ext_perimeter ?? ''}
                onChange={(e) => updateConfirmedField('ext_perimeter', parseFloat(e.target.value) || 0)}
                style={warnStyle('ext_perimeter')}
              />
              {renderFieldWarnHint('ext_perimeter')}
            </div>
            <div>
              <label style={{ display: 'block', marginBottom: '6px', fontSize: '0.85rem', fontWeight: 600 }}>
                {isArabic ? 'الجدران الداخلية 20 سم (متر)' : 'Internal Walls 20cm Length (m)'}
                {renderSourceBadge('int_walls_20cm_m')}
              </label>
              <input
                type="number" step="0.01" className="form-input" required
                value={confirmedData.int_walls_20cm_m ?? ''}
                onChange={(e) => updateConfirmedField('int_walls_20cm_m', parseFloat(e.target.value) || 0)}
                style={warnStyle('int_walls_20cm_m')}
              />
              {renderFieldWarnHint('int_walls_20cm_m')}
            </div>
            <div>
              <label style={{ display: 'block', marginBottom: '6px', fontSize: '0.85rem', fontWeight: 600 }}>
                {isArabic ? 'الجدران الداخلية 10 سم (متر)' : 'Internal Walls 10cm Length (m)'}
                {renderSourceBadge('int_walls_10cm_m')}
              </label>
              <input
                type="number" step="0.01" className="form-input" required
                value={confirmedData.int_walls_10cm_m ?? ''}
                onChange={(e) => updateConfirmedField('int_walls_10cm_m', parseFloat(e.target.value) || 0)}
                style={warnStyle('int_walls_10cm_m')}
              />
              {renderFieldWarnHint('int_walls_10cm_m')}
            </div>
            <div>
              <label style={{ display: 'block', marginBottom: '6px', fontSize: '0.85rem', fontWeight: 600 }}>
                {isArabic ? 'محيط السقف (متر)' : 'Roof Perimeter (m)'}
                {renderSourceBadge('roof_perimeter')}
              </label>
              <input
                type="number" step="0.01" className="form-input" required
                value={confirmedData.roof_perimeter ?? ''}
                onChange={(e) => updateConfirmedField('roof_perimeter', parseFloat(e.target.value) || 0)}
              />
            </div>
            <div>
              <label style={{ display: 'block', marginBottom: '6px', fontSize: '0.85rem', fontWeight: 600 }}>
                {isArabic ? 'مساحة السقف (متر مربع)' : 'Roof Slab Area (m²)'}
                {renderSourceBadge('roof_slab_area')}
              </label>
              <input
                type="number" step="0.01" className="form-input" required
                value={confirmedData.roof_slab_area ?? ''}
                onChange={(e) => updateConfirmedField('roof_slab_area', parseFloat(e.target.value) || 0)}
              />
            </div>
            <div>
              <label style={{ display: 'block', marginBottom: '6px', fontSize: '0.85rem', fontWeight: 600 }}>
                {isArabic ? 'طول السور الخارجي (متر)' : 'Compound Wall Length (m)'}
                {confirmedData.compound_length_is_estimated && <span style={{ color: '#d97706', fontSize: '0.75rem', marginLeft: '5px' }}>{isArabic ? ' (تقديري)' : ' (Estimated)'}</span>}
                {renderSourceBadge('compound_length')}
              </label>
              <input
                type="number" step="0.01" className="form-input" required
                value={confirmedData.compound_length ?? ''}
                onChange={(e) => updateConfirmedField('compound_length', parseFloat(e.target.value) || 0)}
                style={warnStyle('compound_length', confirmedData.compound_length_is_estimated)}
              />
              {renderFieldWarnHint('compound_length')}
            </div>
            <div>
              <label style={{ display: 'block', marginBottom: '6px', fontSize: '0.85rem', fontWeight: 600 }}>
                {isArabic ? 'إجمالي عدد الأبواب' : 'Total Door Count (Nr)'}
                {confirmedData.openings?.totals?.door_count_is_estimated && <span style={{ color: '#d97706', fontSize: '0.75rem', marginLeft: '5px' }}>{isArabic ? ' (تقديري)' : ' (Estimated)'}</span>}
                {renderSourceBadge('door_count')}
              </label>
              <input
                type="number" step="1" className="form-input" required
                value={displayDoorTotal}
                onChange={(e) => updateOpeningField('door_count', parseInt(e.target.value) || 0)}
                style={warnStyle('door_count', confirmedData.openings?.totals?.door_count_is_estimated)}
              />
              {renderFieldWarnHint('door_count')}
            </div>
            <div>
              <label style={{ display: 'block', marginBottom: '6px', fontSize: '0.85rem', fontWeight: 600 }}>
                {isArabic ? 'إجمالي مساحة النوافذ (متر مربع)' : 'Total Window Area (m²)'}
                {confirmedData.openings?.totals?.window_area_is_estimated && <span style={{ color: '#d97706', fontSize: '0.75rem', marginLeft: '5px' }}>{isArabic ? ' (تقديري)' : ' (Estimated)'}</span>}
                {renderSourceBadge('window_area')}
              </label>
              <input
                type="number" step="0.01" className="form-input" required
                value={displayWindowArea}
                onChange={(e) => updateOpeningField('window_area', parseFloat(e.target.value) || 0)}
                style={warnStyle('window_area', confirmedData.openings?.totals?.window_area_is_estimated || confirmedData.openings?._needs_size_review)}
              />
              {renderFieldWarnHint('window_area')}
            </div>
          </div>

          {/* Per-type Doors & Windows breakdown (count + area each) */}
          {(confirmedData.openings?.windows?.length > 0 || confirmedData.openings?.doors?.length > 0) && (
            <div style={{ marginTop: '10px', background: 'rgba(15,23,42,0.03)', border: '1px solid var(--border-color)', borderRadius: '8px', padding: '16px', textAlign: isArabic ? 'right' : 'left' }}>
              <h4 style={{ fontSize: '1rem', fontWeight: 700, marginBottom: '12px', display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
                {isArabic ? 'تفصيل النوافذ والأبواب (لكل نوع)' : 'Windows & Doors Breakdown (per type)'}
                {confirmedData.openings?._source === 'vector_text' && (
                  <span style={{ fontSize: '0.7rem', background: '#dcfce7', color: '#166534', padding: '2px 8px', borderRadius: '10px', fontWeight: 600 }}>
                    {isArabic ? '✓ قراءة دقيقة من المخطط' : '✓ Read from drawing'}
                  </span>
                )}
                {confirmedData.openings?._needs_size_review && (
                  <span style={{ fontSize: '0.7rem', background: '#fef3c7', color: '#b45309', padding: '2px 8px', borderRadius: '10px', fontWeight: 600 }}>
                    {isArabic ? 'بعض المقاسات تحتاج مراجعة' : 'Some sizes need review'}
                  </span>
                )}
              </h4>

              {confirmedData.openings?.windows?.length > 0 && (
                <div style={{ marginBottom: '18px', overflowX: 'auto' }}>
                  <div style={{ fontWeight: 600, fontSize: '0.85rem', marginBottom: '6px', color: 'var(--text-secondary)' }}>{isArabic ? 'النوافذ' : 'Windows'}</div>
                  <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '0.82rem' }}>
                    <thead>
                      <tr style={{ borderBottom: '1px solid var(--border-color)' }}>
                        <th style={{ padding: '6px 4px' }}>{isArabic ? 'الرمز' : 'Mark'}</th>
                        <th style={{ padding: '6px 4px' }}>{isArabic ? 'المقاس (عرض×ارتفاع)' : 'Size (W×H)'}</th>
                        <th style={{ padding: '6px 4px' }}>{isArabic ? 'العدد' : 'Count'}</th>
                        <th style={{ padding: '6px 4px' }}>{isArabic ? 'المساحة (م²)' : 'Area (m²)'}</th>
                      </tr>
                    </thead>
                    <tbody>
                      {winRows.map((w, i) => {
                        const wm = _rowDimM(w, 'width_m', 'width', 'width_mm');
                        const hm = _rowDimM(w, 'height_m', 'height', 'height_mm');
                        const c = _rowCount(w);
                        const missingDim = wm <= 0 || hm <= 0;
                        return (
                          <tr key={i} style={{ borderBottom: '1px solid rgba(148,163,184,0.25)', backgroundColor: missingDim ? 'rgba(245, 158, 11, 0.14)' : 'transparent' }}>
                            <td style={{ padding: '5px 4px', fontWeight: 600 }}>{w.mark || `W${i + 1}`}</td>
                            <td style={{ padding: '5px 4px' }}>
                              {(wm > 0 && hm > 0) ? `${wm.toFixed(2)} × ${hm.toFixed(2)}` : (isArabic ? '— غير موجود، أدخل المقاس' : '— Not found, please verify')}
                              {missingDim && (
                                <span
                                  title={isArabic ? 'تعذّر قراءة المقاس — يُرجى إدخاله' : 'size could not be read — please enter it'}
                                  style={{ color: '#d97706', marginInlineStart: '5px', display: 'inline-flex', verticalAlign: 'middle' }}
                                >
                                  <AlertTriangle size={13} />
                                </span>
                              )}
                              {w.size_source === 'vision' && wm > 0 && hm > 0 && (
                                <span
                                  title={isArabic ? 'مقاس مقروء بصرياً من الجدول — يُفضّل التأكد' : 'size read visually from the schedule — best to verify'}
                                  style={{ color: 'var(--primary)', marginInlineStart: '5px', display: 'inline-flex', verticalAlign: 'middle' }}
                                >
                                  <Eye size={13} />
                                </span>
                              )}
                            </td>
                            <td style={{ padding: '5px 4px' }}>{c}</td>
                            <td style={{ padding: '5px 4px' }}>{(wm * hm * c).toFixed(2)}</td>
                          </tr>
                        );
                      })}
                    </tbody>
                    <tfoot>
                      <tr style={{ borderTop: '2px solid var(--border-color)', fontWeight: 700 }}>
                        <td colSpan={3} style={{ padding: '6px 4px' }}>{isArabic ? 'إجمالي مساحة النوافذ' : 'Total Window Area'}</td>
                        <td style={{ padding: '6px 4px' }}>
                          {tableWindowArea.toFixed(2)} m²
                        </td>
                      </tr>
                    </tfoot>
                  </table>
                </div>
              )}

              {confirmedData.openings?.doors?.length > 0 && (
                <div style={{ overflowX: 'auto' }}>
                  <div style={{ fontWeight: 600, fontSize: '0.85rem', marginBottom: '6px', color: 'var(--text-secondary)' }}>{isArabic ? 'الأبواب' : 'Doors'}</div>
                  <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '0.82rem' }}>
                    <thead>
                      <tr style={{ borderBottom: '1px solid var(--border-color)' }}>
                        <th style={{ padding: '6px 4px' }}>{isArabic ? 'الرمز' : 'Mark'}</th>
                        <th style={{ padding: '6px 4px' }}>{isArabic ? 'المقاس (عرض×ارتفاع)' : 'Size (W×H)'}</th>
                        <th style={{ padding: '6px 4px' }}>{isArabic ? 'العدد' : 'Count'}</th>
                      </tr>
                    </thead>
                    <tbody>
                      {doorRows.map((d, i) => {
                        const wm = _rowDimM(d, 'width_m', 'width', 'width_mm');
                        const hm = _rowDimM(d, 'height_m', 'height', 'height_mm');
                        const c = _rowCount(d);
                        return (
                          <tr key={i} style={{ borderBottom: '1px solid rgba(148,163,184,0.25)' }}>
                            <td style={{ padding: '5px 4px', fontWeight: 600 }}>{d.mark || `D${i + 1}`}</td>
                            <td style={{ padding: '5px 4px' }}>{wm > 0 ? `${wm.toFixed(2)} × ${hm.toFixed(2)}` : '—'}</td>
                            <td style={{ padding: '5px 4px' }}>{c}</td>
                          </tr>
                        );
                      })}
                    </tbody>
                    <tfoot>
                      <tr style={{ borderTop: '2px solid var(--border-color)', fontWeight: 700 }}>
                        <td colSpan={2} style={{ padding: '6px 4px' }}>{isArabic ? 'إجمالي عدد الأبواب' : 'Total Door Count'}</td>
                        <td style={{ padding: '6px 4px' }}>
                          {tableDoorTotal} {isArabic ? 'باب' : 'Nr'}
                        </td>
                      </tr>
                    </tfoot>
                  </table>
                </div>
              )}
            </div>
          )}

          {/* Table Editor Button & Modal */}
          <div style={{ marginTop: '15px' }}>
            <button
              type="button"
              onClick={() => setShowTableEditor(true)}
              style={{ background: '#3b82f6', color: 'white', border: 'none', padding: '10px 20px', borderRadius: '6px', fontSize: '0.95rem', cursor: 'pointer', fontWeight: 600, display: 'flex', alignItems: 'center', gap: '8px', boxShadow: '0 4px 6px rgba(59, 130, 246, 0.3)' }}
            >
              {isArabic ? 'محرر الجداول الهندسية (بديل الإدخال اليدوي)' : 'Engineering Schedules Editor (Manual Input)'}
            </button>
            <p style={{ fontSize: '0.8rem', color: 'var(--text-secondary)', marginTop: '8px' }}>
              {isArabic ? 'استخدم هذا المحرر لإدخال جداول القواعد والأعمدة إذا فشل الذكاء الاصطناعي في التعرف عليها بدلاً من الاعتماد على الفرضيات.' : 'Use this editor to manually input footings and columns if AI extraction failed, instead of relying on assumptions.'}
            </p>
          </div>

          {showTableEditor && (
            <ScheduleTableEditorModal
              isArabic={isArabic}
              schedules={confirmedData.schedules}
              onClose={() => setShowTableEditor(false)}
              onSave={(newSchedules) => {
                updateConfirmedField('schedules', newSchedules);
                setShowTableEditor(false);
              }}
            />
          )}

          {/* Engineering Assumptions Section */}
          <div style={{ marginTop: '20px', borderTop: '1px solid #e5e7eb', paddingTop: '20px' }}>
            <h4 style={{ fontSize: '1rem', fontWeight: 600, marginBottom: '12px', display: 'flex', alignItems: 'center', gap: '8px' }}>
              {isArabic ? 'الافتراضات الهندسية (أبعاد ونسب تقديرية قابلة للتعديل)' : 'Engineering Assumptions & Estimators (Editable)'}
            </h4>
            <div className="grid-cols-2" style={{ gap: '15px' }}>
              <div>
                <label style={{ display: 'block', marginBottom: '6px', fontSize: '0.85rem', fontWeight: 600 }}>
                  {isArabic ? 'عمق الحفر من منسوب الأرض (متر)' : 'Excavation Depth below NGL (m)'}
                  {renderSourceBadge('excavation_depth')}
                </label>
                <input
                  type="number" step="0.01" className="form-input" required
                  placeholder={isArabic ? 'أدخل عمق الحفر من مقطع القواعد (م)' : 'Enter founding depth from section (m)'}
                  value={confirmedData.excavation_depth ?? ''}
                  onChange={(e) => updateConfirmedField('excavation_depth', e.target.value === '' ? null : parseFloat(e.target.value))}
                  style={warnStyle('excavation_depth')}
                />
                {renderFieldWarnHint('excavation_depth')}
              </div>
              <div>
                <label style={{ display: 'block', marginBottom: '6px', fontSize: '0.85rem', fontWeight: 600 }}>
                  {isArabic ? 'سماكة خرسانة الأرضية (متر)' : 'Slab on Grade Thickness (m)'}
                  {renderSourceBadge('sog_thickness')}
                </label>
                <input
                  type="number" step="0.01" className="form-input" required
                  value={confirmedData.sog_thickness ?? 0.10}
                  onChange={(e) => updateConfirmedField('sog_thickness', parseFloat(e.target.value) || 0)}
                />
              </div>
              <div>
                <label style={{ display: 'block', marginBottom: '6px', fontSize: '0.85rem', fontWeight: 600 }}>
                  {isArabic ? 'ارتفاع الفيلا الكلي (متر)' : 'Total Villa Height (m)'}
                  {renderSourceBadge('total_villa_height')}
                </label>
                <input
                  type="number" step="0.01" className="form-input" required
                  value={confirmedData.total_villa_height ?? ''}
                  onChange={(e) => updateConfirmedField('total_villa_height', parseFloat(e.target.value) || 0)}
                />
              </div>
              <div>
                <label style={{ display: 'block', marginBottom: '6px', fontSize: '0.85rem', fontWeight: 600 }}>
                  {isArabic ? 'ارتفاع رقاب الأعمدة (متر)' : 'Neck Column Height (m)'}
                  {renderSourceBadge('neck_column_height')}
                </label>
                <input
                  type="number" step="0.01" className="form-input" required
                  placeholder={isArabic ? 'أدخل ارتفاع الرقبة (م)' : 'Enter neck column height (m)'}
                  value={confirmedData.neck_column_height ?? ''}
                  onChange={(e) => updateConfirmedField('neck_column_height', e.target.value === '' ? null : parseFloat(e.target.value))}
                  style={warnStyle('neck_column_height')}
                />
                {renderFieldWarnHint('neck_column_height')}
              </div>
              <div>
                <label style={{ display: 'block', marginBottom: '6px', fontSize: '0.85rem', fontWeight: 600 }}>
                  {isArabic ? 'ارتفاع الطابوق المصمت تحت الميدة (متر)' : 'Solid Block Work Height (m)'}
                  {renderSourceBadge('solid_block_height')}
                </label>
                <input
                  type="number" step="0.01" className="form-input" required
                  placeholder={isArabic ? 'أدخل ارتفاع الطابوق تحت الميدة (م)' : 'Enter sub-grade block height (m)'}
                  value={confirmedData.solid_block_height ?? ''}
                  onChange={(e) => updateConfirmedField('solid_block_height', e.target.value === '' ? null : parseFloat(e.target.value))}
                  style={warnStyle('solid_block_height')}
                />
                {renderFieldWarnHint('solid_block_height')}
              </div>
              <div>
                <label style={{ display: 'block', marginBottom: '6px', fontSize: '0.85rem', fontWeight: 600 }}>
                  {isArabic ? 'حجم خرسانة الدرج لكل دور (م³)' : 'Staircase Concrete Volume per Floor (m³)'}
                  {renderSourceBadge('staircase_volume_per_level')}
                </label>
                <input
                  type="number" step="0.01" className="form-input" required
                  value={confirmedData.staircase_volume_per_level ?? 5.2}
                  onChange={(e) => updateConfirmedField('staircase_volume_per_level', parseFloat(e.target.value) || 0)}
                />
              </div>
              <div>
                <label style={{ display: 'block', marginBottom: '6px', fontSize: '0.85rem', fontWeight: 600 }}>
                  {isArabic ? 'متوسط طول العمود الافتراضي (متر)' : 'Default Column Length (m)'}
                  {renderSourceBadge('default_col_length')}
                </label>
                <input
                  type="number" step="0.01" className="form-input" required
                  value={confirmedData.default_col_length ?? 0.60}
                  onChange={(e) => updateConfirmedField('default_col_length', parseFloat(e.target.value) || 0)}
                />
              </div>
              <div>
                <label style={{ display: 'block', marginBottom: '6px', fontSize: '0.85rem', fontWeight: 600 }}>
                  {isArabic ? 'متوسط عرض العمود الافتراضي (متر)' : 'Default Column Width (m)'}
                  {renderSourceBadge('default_col_width')}
                </label>
                <input
                  type="number" step="0.01" className="form-input" required
                  value={confirmedData.default_col_width ?? 0.20}
                  onChange={(e) => updateConfirmedField('default_col_width', parseFloat(e.target.value) || 0)}
                />
              </div>
            </div>
          </div>

          {hasEstimates ? (
            <div style={{ display: 'flex', flexDirection: 'column', gap: '10px', marginTop: '10px' }}>
              <div style={{
                padding: '12px',
                backgroundColor: '#fffbeb',
                border: '1px solid #fde68a',
                borderRadius: '6px',
                color: '#b45309',
                fontSize: '0.85rem',
                display: 'flex',
                alignItems: 'center',
                gap: '8px'
              }}>
                <AlertTriangle size={16} style={{ flexShrink: 0 }} />
                <span>
                  {isArabic 
                    ? 'تم تقدير بعض القيم المميزة باللون الأصفر تلقائياً بناءً على قواعد هندسية تقريبية لعدم توفرها بالملفات. يرجى مراجعتها وتأكيدها.' 
                    : 'Some values highlighted in yellow have been estimated using standard QS heuristic rules because they were not found in the uploaded documents. Please review and confirm.'}
                </span>
              </div>
              
              <div style={{
                display: 'flex',
                alignItems: 'center',
                gap: '10px',
                padding: '12px',
                backgroundColor: '#eff6ff',
                border: '1px solid #bfdbfe',
                borderRadius: '6px'
              }}>
                <input
                  type="checkbox"
                  id="ack-estimates"
                  checked={acknowledgedEstimates}
                  onChange={(e) => setAcknowledgedEstimates(e.target.checked)}
                  style={{ width: '18px', height: '18px', cursor: 'pointer' }}
                />
                <label htmlFor="ack-estimates" style={{ fontSize: '0.9rem', color: '#1e40af', cursor: 'pointer', fontWeight: 600 }}>
                  {isArabic 
                    ? 'أقر بصحة هذه التقديرات أو قمت بتعديلها يدوياً للمطابقة.' 
                    : 'I verify these estimated values are correct or I have manually adjusted them.'}
                </label>
              </div>
            </div>
          ) : null}

          <button 
            type="submit" 
            className="btn btn-primary" 
            style={{ width: '100%', marginTop: '15px', padding: '12px' }} 
            disabled={loading || (hasEstimates && !acknowledgedEstimates)}
          >
            {loading ? (
              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'center', gap: '8px' }}>
                <div className="spin-anim" style={{ width: '16px', height: '16px', border: '2px solid white', borderTopColor: 'transparent', borderRadius: '50%' }}></div>
                <span>{isArabic ? 'جاري الحفظ والانتقال...' : 'Saving & Proceeding...'}</span>
              </div>
            ) : (
              isArabic ? 'تأكيد البيانات والانتقال لحساب الكميات' : 'Confirm Data & Open Calculations Panel'
            )}
          </button>
        </form>
      </div>
    );
  }

  if (currentStep === 5) {
    return (
      <div className="glass-panel" style={{ padding: '30px', maxWidth: '700px', margin: '0 auto' }}>
        <h3 style={{ fontSize: '1.3rem', fontWeight: 800, marginBottom: '8px' }}>
          {isArabic ? '5. إعدادات حساب كميات الهيكل الإنشائي والتشطيبات' : '5. Structural & Finishes Calculation Settings'}
        </h3>
        <p style={{ color: 'var(--text-secondary)', fontSize: '0.9rem', marginBottom: '25px' }}>
          {isArabic 
            ? 'اضبط إعدادات الارتفاع وعدد الأدوار لتشغيل محرك الحسابات الهندسية.'
            : 'Adjust the height values, floor layers, and excavation depths to compute the takeoff sheet.'}
        </p>

        <form onSubmit={handleRunCalculation} style={{ display: 'flex', flexDirection: 'column', gap: '20px' }}>
          <div className="grid-cols-2" style={{ gap: '20px' }}>
            <div>
              <label style={{ display: 'block', marginBottom: '8px', fontSize: '0.9rem', fontWeight: 600 }}>
                {isArabic ? 'عدد الأدوار الإجمالي' : 'Number of Villa Floors'}
              </label>
              <select 
                className="form-input"
                value={calcParams.num_floors}
                onChange={(e) => setCalcParams({ ...calcParams, num_floors: parseInt(e.target.value) || 2 })}
              >
                <option value={1}>{isArabic ? 'دور واحد (أرضي فقط)' : '1 Floor (Ground Only)'}</option>
                <option value={2}>{isArabic ? 'دورين (أرضي + أول)' : '2 Floors (Ground + 1st)'}</option>
                <option value={3}>{isArabic ? '3 أدوار (أرضي + أول + ثاني)' : '3 Floors (Ground + 1st + 2nd)'}</option>
              </select>
            </div>

            <div>
              <label style={{ display: 'block', marginBottom: '8px', fontSize: '0.9rem', fontWeight: 600 }}>
                {isArabic ? 'عمق الحفر الافتراضي (متر)' : 'Default Soil Excavation Depth (m)'}
              </label>
              <input
                type="number" step="0.05" className="form-input" required
                value={calcParams.excavation_depth}
                onChange={(e) => setCalcParams({ ...calcParams, excavation_depth: parseFloat(e.target.value) || 1.25 })}
              />
            </div>

            <div>
              <label style={{ display: 'block', marginBottom: '8px', fontSize: '0.9rem', fontWeight: 600 }}>
                {isArabic ? 'ارتفاع الدور الأرضي (متر)' : 'Ground Floor Height (m)'}
              </label>
              <input
                type="number" step="0.1" className="form-input" required
                value={calcParams.gf_height}
                onChange={(e) => setCalcParams({ ...calcParams, gf_height: parseFloat(e.target.value) || 4.0 })}
              />
            </div>

            {calcParams.num_floors >= 2 && (
              <div>
                <label style={{ display: 'block', marginBottom: '8px', fontSize: '0.9rem', fontWeight: 600 }}>
                  {isArabic ? 'ارتفاع الدور الأول (متر)' : '1st Floor Height (m)'}
                </label>
                <input
                  type="number" step="0.1" className="form-input" required
                  value={calcParams.f1_height}
                  onChange={(e) => setCalcParams({ ...calcParams, f1_height: parseFloat(e.target.value) || 4.0 })}
                />
              </div>
            )}

            <div>
              <label style={{ display: 'block', marginBottom: '8px', fontSize: '0.9rem', fontWeight: 600 }}>
                {isArabic ? 'سماكة البلوك المصمت (تحت الأرض)' : 'Substructure Solid Block'}
              </label>
              <select 
                className="form-input"
                value={calcParams.solid_block_thickness || '200mm'}
                onChange={(e) => setCalcParams({ ...calcParams, solid_block_thickness: e.target.value })}
              >
                <option value="150mm">150 mm (6")</option>
                <option value="200mm">200 mm (8")</option>
                <option value="250mm">250 mm (10")</option>
              </select>
            </div>
            
            <div>
              <label style={{ display: 'block', marginBottom: '8px', fontSize: '0.9rem', fontWeight: 600 }}>
                {isArabic ? 'سماكة البلوك المعزول (خارجي)' : 'External Thermal Block'}
              </label>
              <select 
                className="form-input"
                value={calcParams.thermal_block_thickness || '200mm'}
                onChange={(e) => setCalcParams({ ...calcParams, thermal_block_thickness: e.target.value })}
              >
                <option value="150mm">150 mm (6")</option>
                <option value="200mm">200 mm (8")</option>
                <option value="250mm">250 mm (10")</option>
              </select>
            </div>

            <div>
              <label style={{ display: 'block', marginBottom: '8px', fontSize: '0.9rem', fontWeight: 600 }}>
                {isArabic ? 'سماكة البلوك المفرغ (داخلي)' : 'Internal Hollow Block'}
              </label>
              <select 
                className="form-input"
                value={calcParams.hollow_block_thickness || '100mm'}
                onChange={(e) => setCalcParams({ ...calcParams, hollow_block_thickness: e.target.value })}
              >
                <option value="100mm">100 mm (4")</option>
                <option value="150mm">150 mm (6")</option>
                <option value="200mm">200 mm (8")</option>
              </select>
            </div>
          </div>

          {/* Roof stair-room control for the top floor (auto-detected, editable) */}
          {calcParams.num_floors >= 2 && (
            <div style={{ marginTop: '10px', background: 'rgba(15,23,42,0.03)', border: '1px solid var(--border-color)', borderRadius: '8px', padding: '14px', textAlign: isArabic ? 'right' : 'left' }}>
              <label style={{ display: 'flex', alignItems: 'center', gap: '8px', cursor: 'pointer', fontWeight: 600 }}>
                <input
                  type="checkbox"
                  checked={!!calcParams.top_floor_is_stair_room}
                  onChange={(e) => setCalcParams({ ...calcParams, top_floor_is_stair_room: e.target.checked })}
                  style={{ width: '18px', height: '18px' }}
                />
                {isArabic ? 'الدور العلوي غرفة درج سطح فقط (ليس دوراً كاملاً)' : 'Top floor is a roof stair-room only (not a full floor)'}
                {calcParams.top_floor_is_stair_room && (
                  <span style={{ fontSize: '0.7rem', background: '#dcfce7', color: '#166534', padding: '2px 8px', borderRadius: '10px' }}>
                    {isArabic ? 'مكتشف تلقائياً' : 'auto-detected'}
                  </span>
                )}
              </label>
              <p style={{ fontSize: '0.78rem', color: 'var(--text-secondary)', margin: '6px 26px 0' }}>
                {isArabic
                  ? 'فعّله إذا كان الدور العلوي سطحاً مفتوحاً بغرفة درج فقط — فتُحسب التشطيبات من الغرفة لا من المبنى كله (يصحّح تضخّم البلوك واللياسة).'
                  : 'Enable if the top level is an open roof with only a staircase room — finishes are then computed from that small room, not the whole building.'}
              </p>
              {calcParams.top_floor_is_stair_room && (
                <div className="grid-cols-2" style={{ gap: '12px', marginTop: '10px' }}>
                  <div>
                    <label style={{ display: 'block', marginBottom: '4px', fontSize: '0.82rem', fontWeight: 600 }}>{isArabic ? 'مساحة غرفة الدرج (م²)' : 'Stair-room area (m²)'}</label>
                    <input type="number" step="0.1" className="form-input" placeholder={isArabic ? 'تلقائي' : 'auto'}
                      value={calcParams.stair_room_area} onChange={(e) => setCalcParams({ ...calcParams, stair_room_area: e.target.value })} />
                  </div>
                  <div>
                    <label style={{ display: 'block', marginBottom: '4px', fontSize: '0.82rem', fontWeight: 600 }}>{isArabic ? 'محيط غرفة الدرج (م)' : 'Stair-room perimeter (m)'}</label>
                    <input type="number" step="0.1" className="form-input" placeholder={isArabic ? 'تلقائي' : 'auto'}
                      value={calcParams.stair_room_perimeter} onChange={(e) => setCalcParams({ ...calcParams, stair_room_perimeter: e.target.value })} />
                  </div>
                </div>
              )}
            </div>
          )}

          <div style={{ marginTop: '10px' }}>
            <label style={{ display: 'flex', alignItems: 'center', gap: '8px', cursor: 'pointer', fontWeight: 600 }}>
              <input
                type="checkbox"
                checked={calcParams.include_road_base}
                onChange={(e) => setCalcParams({ ...calcParams, include_road_base: e.target.checked })}
                style={{ width: '18px', height: '18px' }}
              />
              {isArabic ? 'تضمين طبقة تحت الأساسات (Road Base)' : 'Include Sub-Structure Road Base Layer'}
            </label>
          </div>

          <button type="submit" className="btn btn-primary" style={{ width: '100%', marginTop: '10px', padding: '12px' }} disabled={loading}>
            {loading ? (
              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'center', gap: '8px' }}>
                <div className="spin-anim" style={{ width: '16px', height: '16px', border: '2px solid white', borderTopColor: 'transparent', borderRadius: '50%' }}></div>
                <span>{isArabic ? 'جاري حساب الكميات بالمعادلات الهندسية...' : 'Calculating concrete volumes...'}</span>
              </div>
            ) : (
              isArabic ? 'تشغيل حساب كميات الهيكل والتشطيبات' : 'Calculate & Generate Takeoff Bill'
            )}
          </button>
        </form>
      </div>
    );
  }

  return null;
}
