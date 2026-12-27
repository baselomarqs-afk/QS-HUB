import { useState, useEffect, useCallback } from 'react';
import { 
  Upload, CheckCircle, Play, 
  Layers, Check, FileSpreadsheet, FileText
} from 'lucide-react';
import UploadStep from './workflow/UploadStep';
import ClassifyStep from './workflow/ClassifyStep';
import ExtractStep from './workflow/ExtractStep';
import LoadingOverlay from './common/LoadingOverlay';
import VerifyStep from './workflow/VerifyStep';
import BoqStep from './workflow/BoqStep';
import FeedbackModal from './common/FeedbackModal';

const API_URL = "/api/workflow";

export default function Workflow({ token, project, isArabic, onNavigate, onProjectComplete }) {
  const [currentStep, setCurrentStep] = useState(1);
  const [loading, setLoading] = useState(false);
  const [loadingText, setLoadingText] = useState('');
  const [loadingSubtext, setLoadingSubtext] = useState('');
  const [message, setMessage] = useState('');
  
  // File Upload State
  const [strFiles, setStrFiles] = useState([]);
  const [archFiles, setArchFiles] = useState([]);
  const [dxfFiles, setDxfFiles] = useState([]);
  
  // Classification State
  const [classifiedPages, setClassifiedPages] = useState([]);
  const [selectedPageIndex, setSelectedPageIndex] = useState(0);
  
  // Extraction State
  const [extractionResults, setExtractionResults] = useState(null);
  
  // Confirm/Verify State
  const [confirmedData, setConfirmedData] = useState({
    longest_length: 0,
    longest_width: 0,
    plot_area: 0,
    gf_area: 0,
    ext_perimeter: 0,
    roof_perimeter: 0,
    roof_slab_area: 0,
    compound_length: 0,
    total_villa_height: 0,
    parapet_height: null,
    excavation_depth: null,
    neck_column_height: null,
    solid_block_height: null,
    staircase_volume_per_level: 5.2,
    schedules: {},
    floors: {},
    walls: {},
    openings: {}
  });
  
  // Calculation Parameters
  const [calcParams, setCalcParams] = useState({
    num_floors: 2,
    gf_height: 4.0,
    f1_height: 4.0,
    f2_height: 4.0,
    excavation_depth: 1.25,
    include_road_base: true,
    concrete_grade: "C30/37",
    solid_block_thickness: "200mm",
    thermal_block_thickness: "200mm",
    hollow_block_thickness: "100mm",
    // Roof stair-room handling for the top floor (auto-detected, user-editable)
    top_floor_is_stair_room: false,
    stair_room_area: "",
    stair_room_perimeter: ""
  });
  
  // Review / BOQ Items
  const [boqItems, setBoqItems] = useState([]);
  const [boqMeta, setBoqMeta] = useState({ needs_input: [], estimates: [] });
  const [sanityWarnings, setSanityWarnings] = useState([]);
  
  const [showFeedback, setShowFeedback] = useState(false);
  
  // UI States
  const [zoom, setZoom] = useState(1);
  const [acknowledgedEstimates, setAcknowledgedEstimates] = useState(false);

  const renderSourceBadge = (fieldName) => {
    const source = confirmedData.sources?.[fieldName] || '';
    if (!source) return null;
    
    let badgeColor = '#3b82f6'; // blue for AI
    let bgColor = '#eff6ff';
    let confidence = '85%';
    
    if (source.includes('Verified') || source.includes('DXF')) {
      badgeColor = '#10b981'; // green for user verified or exact DXF CAD layers
      bgColor = '#ecfdf5';
      confidence = '100%';
    } else if (source.includes('CV')) {
      badgeColor = '#8b5cf6'; // purple for CV
      bgColor = '#f5f3ff';
      confidence = '70%';
    } else if (source.toLowerCase().includes('missing') || source.includes('Confirm') || source.includes('Unverified')) {
      badgeColor = '#d97706'; // amber for missing / needs confirmation
      bgColor = '#fffbeb';
      confidence = isArabic ? 'مطلوب تأكيد' : 'Confirm';
    } else if (source.includes('Fallback') || source.includes('Heuristic') || source.includes('Estimated')) {
      badgeColor = '#f59e0b'; // orange for math fallback/estimates
      bgColor = '#fffbeb';
      confidence = '50%';
    } else if (source.includes('Default')) {
      badgeColor = '#6b7280'; // gray for default
      bgColor = '#f3f4f6';
      confidence = 'Standard';
    }
    
    return (
      <span style={{ 
        marginLeft: '8px', 
        padding: '2px 6px', 
        borderRadius: '4px', 
        fontSize: '0.7rem', 
        fontWeight: 600,
        color: badgeColor,
        backgroundColor: bgColor,
        border: `1.5px solid ${badgeColor}`
      }}>
        {source} ({confidence})
      </span>
    );
  };

  const updateConfirmedField = (fieldName, value) => {
    setConfirmedData(prev => {
      const updated = { ...prev };
      updated[fieldName] = value;
      if (!updated.sources) updated.sources = {};
      updated.sources[fieldName] = "User Verified";
      if (updated.field_warnings && updated.field_warnings[fieldName]) {
        const nextWarn = { ...updated.field_warnings };
        delete nextWarn[fieldName];
        updated.field_warnings = nextWarn;
      }
      if (updated.field_meta && updated.field_meta[fieldName]) {
        updated.field_meta = {
          ...updated.field_meta,
          [fieldName]: {
            ...updated.field_meta[fieldName],
            value,
            confidence: value === null || value === '' ? 'missing' : 'high',
            needs_confirmation: value === null || value === '',
          },
        };
      }
      if (fieldName === 'compound_length') {
        updated.compound_length_is_estimated = false;
      }
      return updated;
    });
  };

  const updateOpeningField = (subField, value) => {
    setConfirmedData(prev => {
      const updated = {
        ...prev,
        openings: {
          ...(prev.openings || {}),
          totals: { ...(prev.openings?.totals || {}) }
        },
        sources: { ...(prev.sources || {}) }
      };
      updated.openings.totals[subField] = value;
      updated.sources[subField] = "User Verified";
      if (prev.field_warnings && prev.field_warnings[subField]) {
        const nextWarn = { ...prev.field_warnings };
        delete nextWarn[subField];
        updated.field_warnings = nextWarn;
      }
      
      if (subField === 'door_count') {
        const parsedDoors = parseInt(value) || 0;
        updated.openings.totals.door_count_is_estimated = false;
        updated.openings.totals.user_edited_door_count = true;
        updated.openings.user_override_door_count = parsedDoors;
        updated.total_doors_count = parsedDoors;
      } else if (subField === 'window_area') {
        const parsedWin = parseFloat(value) || 0;
        updated.openings.totals.window_area_is_estimated = false;
        updated.openings.totals.user_edited_window_area = true;
        updated.openings.user_override_window_area = parsedWin;
        updated.total_windows_area = parsedWin;
      }
      return updated;
    });
  };

  const hasEstimates = !!(confirmedData.compound_length_is_estimated ||
                       confirmedData.openings?.totals?.door_count_is_estimated || 
                       confirmedData.openings?.totals?.window_area_is_estimated);

  const projectId = project?.id;
  const [extractionProgress, setExtractionProgress] = useState(null);
  const [boqRevisions, setBoqRevisions] = useState([]);

  const fetchBoqRevisions = useCallback(async (pid = projectId) => {
    if (!pid || !token) return;
    try {
      const res = await fetch(`${API_URL}/boq/revisions?project_id=${pid}`, {
        headers: { 'Authorization': `Bearer ${token}` },
      });
      if (res.ok) {
        const list = await res.json();
        setBoqRevisions(Array.isArray(list) ? list : []);
      }
    } catch {
      // non-fatal
    }
  }, [projectId, token]);

  useEffect(() => {
    if (!projectId) return;
    let active = true;
    (async () => {
      try {
        // Fetch from /api/projects/active (correct endpoint!) with fallback to saved /api/projects/{id}
        let state = null;
        let restoredStep = null;

        const res = await fetch(`/api/projects/active?project_id=${projectId}`, {
          headers: { 'Authorization': `Bearer ${token}` }
        });
        if (active && res.ok) {
          const text = await res.text();
          if (text) {
            try {
              const data = JSON.parse(text);
              if (data.has_active && data.state_data) {
                state = typeof data.state_data === 'string' ? JSON.parse(data.state_data) : data.state_data;
                restoredStep = Number(data.current_step || state?.current_step || 0) || null;
              }
            } catch { /* fallback below */ }
          }
        }

        // Fallback: load directly from saved qto_projects history row when not in active table
        if (active && !state) {
          const resSaved = await fetch(`/api/projects/${projectId}`, {
            headers: { 'Authorization': `Bearer ${token}` }
          });
          if (active && resSaved.ok) {
            const saved = await resSaved.json();
            if (saved?.state_data) {
              state = typeof saved.state_data === 'string' ? JSON.parse(saved.state_data) : saved.state_data;
            }
            restoredStep = Number(saved?.current_step || state?.current_step || 0) || null;
            if (!state && saved?.boq_data) {
              const bData = typeof saved.boq_data === 'string' ? JSON.parse(saved.boq_data) : saved.boq_data;
              state = { boq_items: bData?.items || [] };
            }
          }
        }

        if (!active || !state) return;

        if (state.classified_pages) setClassifiedPages(state.classified_pages);
        if (state.extraction_results) setExtractionResults(state.extraction_results);
        if (state.sanity_warnings) setSanityWarnings(state.sanity_warnings);
        if (state.confirmed_auto_data) {
          setConfirmedData(prev => ({
            ...prev,
            staircase_volume_per_level: 5.2,
            sog_thickness: 0.10,
            default_col_length: 0.60,
            default_col_width: 0.20,
            ...state.confirmed_auto_data
          }));
        }
        if (state.boq_items) setBoqItems(state.boq_items);
        if (state.boq_meta) setBoqMeta(state.boq_meta);
        // Pre-fill the auto-detected roof stair-room flag for the top floor.
        {
          const cad = state.confirmed_auto_data || {};
          const ftypes = cad.floor_types || state.floor_types || {};
          const fls = cad.floors || {};
          const nf = state.num_floors || (fls['2f'] ? 3 : (fls['1f'] ? 2 : (cad.structural_levels || 2)));
          const topFk = nf >= 3 ? '2f' : '1f';
          const topIsStair = ftypes[topFk] === 'stair_room';
          const topFloor = fls[topFk] || {};
          const extGfH = Number(state.gf_height || cad.gf_height || fls.gf?.height || 0);
          const extF1H = Number(state.f1_height || cad.f1_height || fls['1f']?.height || 0);
          const extF2H = Number(state.f2_height || cad.f2_height || fls['2f']?.height || 0);
          setCalcParams(prev => ({
            ...prev,
            num_floors: nf,
            gf_height: (extGfH >= 2.5 && extGfH <= 6.5) ? extGfH : prev.gf_height,
            f1_height: (extF1H >= 2.5 && extF1H <= 6.5) ? extF1H : prev.f1_height,
            f2_height: (extF2H >= 2.5 && extF2H <= 6.5) ? extF2H : prev.f2_height,
            top_floor_is_stair_room: topIsStair,
            stair_room_area: (topIsStair && topFloor.is_stair_room) ? (topFloor.area ?? '') : prev.stair_room_area,
            stair_room_perimeter: (topIsStair && topFloor.is_stair_room) ? (topFloor.ext_perimeter ?? '') : prev.stair_room_perimeter,
          }));
        }
        if (state.num_floors) setCalcParams(prev => ({
          ...prev,
          num_floors: state.num_floors,
          gf_height: state.gf_height || 4.0,
          f1_height: state.f1_height || 4.0,
          f2_height: state.f2_height || 4.0,
          excavation_depth: state.excavation_depth ?? '',
          include_road_base: state.include_road_base !== false,
          concrete_grade: state.concrete_grade || "C30/37",
          solid_block_thickness: state.solid_block_thickness || "200mm",
          thermal_block_thickness: state.thermal_block_thickness || "200mm",
          hollow_block_thickness: state.hollow_block_thickness || "100mm"
        }));

        // Restore the user's actual step instead of resetting to empty Step 1!
        const inferredStep =
          restoredStep ||
          (state.boq_items?.length > 0 ? 6 :
            (state.extraction_results && Object.keys(state.extraction_results).length > 0 ? 4 :
              (state.classified_pages?.length > 0 ? 2 : 1)));
        setCurrentStep(inferredStep === 7 ? 8 : inferredStep);
        if (inferredStep >= 6) {
          fetchBoqRevisions(projectId);
        }
      } catch (err) {
        console.error(err);
      }
    })();
    return () => { active = false; };
  }, [projectId, token, fetchBoqRevisions]);

  const saveActiveState = async (step, overrideState = {}) => {
    try {
      const stateToSave = {
        project_id: project.id,
        project_name: project.name,
        current_step: step,
        classified_pages: classifiedPages,
        extraction_results: extractionResults,
        confirmed_auto_data: confirmedData,
        boq_items: boqItems,
        boq_meta: boqMeta,
        ...calcParams,
        ...overrideState
      };
      
      await fetch("/api/projects", {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'Authorization': `Bearer ${token}`
        },
        body: JSON.stringify({
          project_id: project.id,
          project_name: project.name,
          current_step: step,
          state_data: stateToSave,
          boq_data: { items: boqItems.filter(item => !item._is_header) }
        })
      });
    } catch (err) {
      console.error(err);
    }
  };

  // Step 1: Upload Files
  const handleUpload = async (e) => {
    e.preventDefault();
    if ((strFiles.length === 0 && archFiles.length === 0) || loading) return;

    setLoading(true);
    setLoadingText(isArabic ? 'جاري قراءة المخططات...' : 'Uploading & Processing Blueprints...');
    setMessage('');

    const safeJsonFetch = async (url, options = {}) => {
      const res = await fetch(url, options);
      const text = await res.text();
      let data = null;
      if (text) {
        try {
          data = JSON.parse(text);
        } catch { /* ignore non-JSON body */ }
      }
      if (!res.ok) {
        const msg = data?.detail || (res.status === 504 ? (isArabic ? 'انتهت مهلة استجابة الخادم (504). يرجى المحاولة مجدداً.' : 'Server gateway timeout (504). Please try again.') : (isArabic ? `فشل طلب الخادم (رمز ${res.status}).` : `Server request failed (HTTP ${res.status}).`));
        throw new Error(msg);
      }
      if (!data) {
        throw new Error(isArabic ? `تنسيق رد غير صالح من الخادم (رمز ${res.status}).` : `Invalid response format from server (HTTP ${res.status}).`);
      }
      return data;
    };

    try {
      const formData = new FormData();
      formData.append('project_id', project.id);
      
      let hasStr = false;
      if (strFiles.length > 0) {
        hasStr = true;
        strFiles.forEach(f => formData.append('str_files', f));
      }
      
      let hasArch = false;
      if (archFiles.length > 0) {
        hasArch = true;
        archFiles.forEach(f => formData.append('arch_files', f));
      }

      if (dxfFiles.length > 0) {
        dxfFiles.forEach(f => formData.append('dxf_files', f));
      }

      if (hasStr || hasArch) {
        setLoadingSubtext(isArabic ? 'جاري رفع المخططات (الإنشائية والمعمارية)...' : 'Uploading Drawings (Structural & Architectural)...');
        await safeJsonFetch(`${API_URL}/upload`, {
          method: 'POST',
          headers: { 'Authorization': `Bearer ${token}` },
          body: formData
        });
      }
      
      setMessage(isArabic ? 'تم رفع المخططات وتقسيمها بنجاح!' : 'Drawings uploaded successfully!');
      
      // Auto run classification
      handleAutoClassify();
    } catch (err) {
      setMessage(`Error: ${err.message}`);
      setLoading(false);
    }
  };

  // Step 2: Auto Classify via non-blocking background worker + polling (eliminates HTTP 502/504 timeouts!)
  const handleAutoClassify = async () => {
    setLoading(true);
    setExtractionProgress(3);
    setLoadingText(isArabic ? 'جاري تصنيف الصفحات...' : 'Classifying Pages...');
    setLoadingSubtext(isArabic ? 'يقوم الذكاء الاصطناعي بالتعرف على نوع كل صفحة في الخلفية...' : 'AI is analyzing and identifying each drawing type safely in the background...');
    try {
      const startRes = await fetch(`${API_URL}/classify/start`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'Authorization': `Bearer ${token}`
        },
        body: JSON.stringify({ project_id: project.id })
      });
      const startText = await startRes.text();
      let startJson = {};
      try { startJson = startText ? JSON.parse(startText) : {}; } catch { /* ignore */ }
      if (!startRes.ok) {
        throw new Error(startJson.detail || `Server error (HTTP ${startRes.status})`);
      }

      const jobId = startJson.job_id;
      if (!jobId) {
        throw new Error(isArabic ? 'تعذر بدء مهمة التصنيف التلقائي.' : 'Failed to start classification job.');
      }

      let consecutiveErrors = 0;
      let pollDelayMs = 3000;
      const maxWaitMs = 15 * 60 * 1000;
      const startedAt = Date.now();

      const getActiveToken = () => localStorage.getItem('qto_token') || token;
      // Proactively refresh session token before starting classification polling
      try {
        const refRes = await fetch('/api/auth/refresh', {
          method: 'POST',
          headers: { 'Authorization': `Bearer ${getActiveToken()}` },
        });
        if (refRes.ok) {
          const refJson = await refRes.json();
          if (refJson?.token) localStorage.setItem('qto_token', refJson.token);
        }
      } catch { /* ignore */ }

      while (Date.now() - startedAt < maxWaitMs) {
        await new Promise((r) => setTimeout(r, pollDelayMs));
        try {
          const stRes = await fetch(`${API_URL}/classify/status/${jobId}`, {
            headers: { 'Authorization': `Bearer ${getActiveToken()}` },
          });
          if (!stRes.ok) {
            if (stRes.status === 429 || stRes.status === 502 || stRes.status === 503) {
              pollDelayMs = Math.min(10000, pollDelayMs + 2000);
              consecutiveErrors += 1;
              if (consecutiveErrors < 15) continue;
            }
            const fatal = new Error(isArabic ? `تعذّر متابعة التصنيف (HTTP ${stRes.status}). يرجى إعادة المحاولة.` : `Classification polling error (HTTP ${stRes.status}). Please retry.`);
            fatal.isFatal = true;
            throw fatal;
          }
          consecutiveErrors = 0;
          pollDelayMs = 3000;
          const info = await stRes.json();

          if (info.status === 'done' && info.result) {
            const pages = info.result.classified_pages || [];
            setClassifiedPages(pages);
            setCurrentStep(2);
            await saveActiveState(2, { classified_pages: pages });
            return;
          }
          if (info.status === 'failed') {
            const fatal = new Error(info.error || (isArabic ? 'فشل التصنيف التلقائي. يرجى المحاولة مرة أخرى.' : 'Auto-classification failed. Please retry.'));
            fatal.isFatal = true;
            throw fatal;
          }
          if (info.progress !== undefined) setExtractionProgress(info.progress);
          if (info.status_text) setLoadingSubtext(info.status_text);
        } catch (pollErr) {
          if (pollErr?.isFatal) throw pollErr;
          consecutiveErrors += 1;
          if (consecutiveErrors >= 8) {
            throw new Error(isArabic ? 'فُقد الاتصال بالسيرفر أثناء التصنيف. يرجى المحاولة مجدداً.' : 'Lost connection during classification. Please retry.', { cause: pollErr });
          }
        }
      }
      throw new Error(isArabic ? 'استغرق التصنيف وقتاً طويلاً. يرجى المحاولة مرة أخرى.' : 'Classification timed out. Please retry.');
    } catch (err) {
      setMessage(`Error: ${err.message}`);
    } finally {
      setLoading(false);
      setExtractionProgress(null);
    }
  };

  const handleSaveClassifications = async () => {
    setLoading(true);
    setLoadingText(isArabic ? 'جاري الحفظ...' : 'Saving Classifications...');
    setLoadingSubtext('');
    try {
      const cleanPages = (classifiedPages || []).map(p => ({
        pdf: p.pdf || 'structural',
        page_index: Number(p.page_index) || 0,
        page_num: Number(p.page_num) || 1,
        text_preview: (p.text_preview || '').slice(0, 200),
        detected_type: p.detected_type || 'unknown',
        confidence: p.confidence || 'low',
        items: Array.isArray(p.items) ? p.items : []
      }));

      let res = null;
      let data = null;
      for (let attempt = 0; attempt < 3; attempt++) {
        res = await fetch(`${API_URL}/classify/save`, {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            'Authorization': `Bearer ${token}`
          },
          body: JSON.stringify({
            project_id: Number(project.id),
            classified_pages: cleanPages
          })
        });
        if (res.status === 429 || res.status === 502 || res.status === 503) {
          await new Promise((r) => setTimeout(r, (attempt + 1) * 2500));
          continue;
        }
        break;
      }
      const text = res ? await res.text() : '';
      if (text) {
        try { data = JSON.parse(text); } catch { /* ignore non-JSON body */ }
      }
      if (!res || !res.ok) {
        throw new Error(data?.detail || (isArabic ? `فشل حفظ التصنيفات (HTTP ${res?.status || 'network'}).` : `Failed to save classifications (HTTP ${res?.status || 'network'}).`));
      }
      
      setCurrentStep(3);
      await saveActiveState(3, { classified_pages: cleanPages });
    } catch (err) {
      setMessage(`Error: ${err.message}`);
    } finally {
      setLoading(false);
    }
  };

  const handleRestoreRevision = async (revId) => {
    if (!project?.id) return;
    setLoading(true);
    setLoadingText(isArabic ? 'جاري استعادة النسخة...' : 'Restoring BOQ Revision...');
    try {
      const res = await fetch(`${API_URL}/boq/revisions/${revId}/restore?project_id=${project.id}`, {
        method: 'POST',
        headers: { 'Authorization': `Bearer ${token}` },
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || 'Failed to restore revision.');
      const pricedItems = (data.boq_items || []).map(item => {
        if (item._is_header) return item;
        return {
          ...item,
          "Unit Price": item["Unit Price"] !== undefined ? parseFloat(item["Unit Price"]) : 0.0,
          "Total": item["Total"] !== undefined ? parseFloat(item["Total"]) : 0.0,
        };
      });
      setBoqItems(pricedItems);
      setMessage(isArabic ? `تمت استعادة النسخة بنجاح (Rev ${data.rev_no}).` : (data.message || 'Revision restored.'));
      await fetchBoqRevisions(project.id);
    } catch (err) {
      alert(err.message);
    } finally {
      setLoading(false);
    }
  };

  const applyExtractionComplete = async (data) => {
    setExtractionResults(data.extraction_results);

    let confirmedObj;
    if (data.confirmed_auto_data && Object.keys(data.confirmed_auto_data).length > 0) {
      confirmedObj = {
        ...confirmedData,
        ...data.confirmed_auto_data,
        floors: { ...(confirmedData.floors || {}), ...(data.confirmed_auto_data.floors || {}) },
        walls: { ...(confirmedData.walls || {}), ...(data.confirmed_auto_data.walls || {}) },
        schedules: { ...(confirmedData.schedules || {}), ...(data.confirmed_auto_data.schedules || {}) },
        openings: data.confirmed_auto_data.openings || confirmedData.openings || {},
      };
      const totals = confirmedObj.openings?.totals || {};
      if (totals.door_count !== undefined) confirmedObj.total_doors_count = totals.door_count;
      if (totals.window_area !== undefined) confirmedObj.total_windows_area = totals.window_area;
    } else {
      confirmedObj = {
        ...confirmedData,
        floors: { ...(confirmedData.floors || {}) },
        walls: { ...(confirmedData.walls || {}) },
        schedules: { ...(confirmedData.schedules || {}) },
        openings: { ...(confirmedData.openings || {}) }
      };

      const floorMap = {
        "ground_floor_plan": "gf",
        "first_floor_plan": "1f",
        "second_floor_plan": "2f",
        "roof_floor_plan": "roof"
      };

      confirmedObj.total_doors_count = 0;
      confirmedObj.total_windows_area = 0;

      Object.values(data.extraction_results || {}).forEach(page => {
        if (!page._ok) return;
        const dtype = page.drawing_type || page.detected_type;
        if (page.longest_length) confirmedObj.longest_length = page.longest_length;
        if (page.longest_width) confirmedObj.longest_width = page.longest_width;
        if (page.plot_area) confirmedObj.plot_area = page.plot_area;
        if (page.compound_length) confirmedObj.compound_length = page.compound_length;
        if (page.total_villa_height) confirmedObj.total_villa_height = page.total_villa_height;

        if (dtype === "ground_floor_plan") {
          if (page.total_floor_area) confirmedObj.gf_area = page.total_floor_area;
          if (page.ext_perimeter) confirmedObj.ext_perimeter = page.ext_perimeter;
          if (page.int_walls_length) confirmedObj.int_walls_length = page.int_walls_length;
          if (page.int_walls_10cm_m !== undefined) confirmedObj.int_walls_10cm_m = page.int_walls_10cm_m;
          if (page.int_walls_20cm_m !== undefined) confirmedObj.int_walls_20cm_m = page.int_walls_20cm_m;
        }

        if (["ground_floor_plan", "first_floor_plan", "second_floor_plan", "roof_floor_plan"].includes(dtype)) {
          if (page.total_doors_count !== undefined) {
            confirmedObj.total_doors_count = (confirmedObj.total_doors_count || 0) + page.total_doors_count;
          }
          if (page.total_windows_area !== undefined) {
            confirmedObj.total_windows_area = (confirmedObj.total_windows_area || 0) + page.total_windows_area;
          }
        }

        if (dtype === "roof_floor_plan" || dtype === "roof_slab") {
          if (page.roof_perimeter) confirmedObj.roof_perimeter = page.roof_perimeter;
          if (page.slab_area) confirmedObj.roof_slab_area = page.slab_area;
        }

        if (floorMap[dtype]) {
          const fk = floorMap[dtype];
          confirmedObj.floors[fk] = {
            area: page.total_floor_area || page.floor_area || 0.0,
            ext_perimeter: page.ext_perimeter || 0.0,
            wet_area: page.wet_area || 0.0,
            wet_perimeter: page.wet_perimeter || 0.0,
            dry_perimeter: page.dry_perimeter || 0.0,
            balcony_area: page.balcony_area || page.balcony_terrace_area_m2 || 0.0,
            height: page.floor_height || 4.0
          };
          confirmedObj.walls[fk] = {
            internal_total_m: page.int_walls_length || 0.0,
            internal_10cm_m: page.int_walls_10cm_m || 0.0,
            internal_20cm_m: page.int_walls_20cm_m || 0.0
          };
        }

        if (page.footings) confirmedObj.schedules.foundation = { footings: page.footings };
        if (page.beams) confirmedObj.schedules[dtype] = { beams: page.beams };
        if (page.columns) confirmedObj.schedules.column_schedule = { columns: page.columns };
        if (page.doors || page.windows) {
          if (page.doors) confirmedObj.openings.doors = page.doors;
          if (page.windows) confirmedObj.openings.windows = page.windows;
        }
      });
    }

    setConfirmedData(confirmedObj);
    setSanityWarnings(data.sanity_warnings || []);
    {
      const ftypes = confirmedObj.floor_types || {};
      const fls = confirmedObj.floors || {};
      const detectedLevels = fls['2f'] ? 3 : (fls['1f'] ? 2 : (confirmedObj.structural_levels || calcParams.num_floors || 2));
      const topFk = detectedLevels >= 3 ? '2f' : '1f';
      const topIsStair = ftypes[topFk] === 'stair_room';
      const topFloor = fls[topFk] || {};
      const extGfH = Number(confirmedObj.gf_height || fls.gf?.height || 0);
      const extF1H = Number(confirmedObj.f1_height || fls['1f']?.height || 0);
      const extF2H = Number(confirmedObj.f2_height || fls['2f']?.height || 0);
      setCalcParams(prev => ({
        ...prev,
        num_floors: detectedLevels,
        gf_height: (extGfH >= 2.5 && extGfH <= 6.5) ? extGfH : prev.gf_height,
        f1_height: (extF1H >= 2.5 && extF1H <= 6.5) ? extF1H : prev.f1_height,
        f2_height: (extF2H >= 2.5 && extF2H <= 6.5) ? extF2H : prev.f2_height,
        top_floor_is_stair_room: topIsStair,
        stair_room_area: (topIsStair && topFloor.is_stair_room) ? (topFloor.area ?? '') : prev.stair_room_area,
        stair_room_perimeter: (topIsStair && topFloor.is_stair_room) ? (topFloor.ext_perimeter ?? '') : prev.stair_room_perimeter,
      }));
    }
    setCurrentStep(4);
    await saveActiveState(4, { extraction_results: data.extraction_results, confirmed_auto_data: confirmedObj });
  };

  // Step 3: Run AI Extraction via non-blocking background worker + polling
  // (prevents Render HTTP timeouts and keeps the server responsive for all users).
  const handleRunExtraction = async () => {
    setLoading(true);
    setExtractionProgress(2);
    setLoadingText(isArabic ? 'جاري الاستخراج بالذكاء الاصطناعي...' : 'AI Extraction in Progress...');
    setLoadingSubtext(isArabic ? 'هذه العملية تعمل في الخلفية بأمان. جاري استخراج الجداول والأبعاد...' : 'Running safely in background worker. Extracting schedules and dimensions...');
    setMessage('');
    try {
      const startRes = await fetch(`${API_URL}/extract/start`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'Authorization': `Bearer ${token}`
        },
        body: JSON.stringify({ project_id: project.id })
      });

      const startText = await startRes.text();
      let startJson = {};
      try { startJson = startText ? JSON.parse(startText) : {}; } catch { /* ignore */ }
      if (!startRes.ok) {
        throw new Error(startJson.detail || `Server Error (HTTP ${startRes.status})`);
      }

      const jobId = startJson.job_id;
      if (!jobId) {
        throw new Error(isArabic ? 'تعذّر بدء مهمة الاستخراج في الخلفية.' : 'Failed to start background extraction job.');
      }

      let consecutiveErrors = 0;
      const maxWaitMs = 25 * 60 * 1000; // 25 min ceiling for very large multi-PDF sets
      const startedAt = Date.now();
      let pollDelayMs = 4000; // Poll every 4s (prevents 429/503 flooding)

      const getActiveToken = () => localStorage.getItem('qto_token') || token;
      // Proactively refresh session token before starting extraction polling (prevents 401 mid-run)
      try {
        const refRes = await fetch('/api/auth/refresh', {
          method: 'POST',
          headers: { 'Authorization': `Bearer ${getActiveToken()}` },
        });
        if (refRes.ok) {
          const refJson = await refRes.json();
          if (refJson?.token) localStorage.setItem('qto_token', refJson.token);
        }
      } catch { /* ignore */ }

      while (Date.now() - startedAt < maxWaitMs) {
        await new Promise((r) => setTimeout(r, pollDelayMs));
        try {
          const stRes = await fetch(`${API_URL}/extract/status/${jobId}`, {
            headers: { 'Authorization': `Bearer ${getActiveToken()}` },
          });
          if (!stRes.ok) {
            if (stRes.status === 429 || stRes.status === 502 || stRes.status === 503) {
              // Transient rate-limit / proxy hiccup -> gently back off and keep polling
              pollDelayMs = Math.min(10000, pollDelayMs + 2000);
              consecutiveErrors += 1;
              if (consecutiveErrors < 15) continue;
            }
            consecutiveErrors += 1;
            if (stRes.status === 404 || consecutiveErrors >= 10) {
              const fatal = new Error(isArabic
                ? 'انقطع الاتصال بمهمة الاستخراج. يرجى الضغط على إعادة الاستخراج (سيُكمل من الصفحات المحفوظة).'
                : 'Connection to the extraction worker was interrupted. Please click Run Extraction again (already-extracted pages are checkpointed).');
              fatal.isFatal = true;
              throw fatal;
            }
            continue;
          }
          consecutiveErrors = 0;
          pollDelayMs = 4000;
          const info = await stRes.json();

          // Check terminal states FIRST so "Extraction failed" NEVER gets stuck inside the loading spinner!
          if (info.status === 'done' && info.result) {
            await applyExtractionComplete(info.result);
            setLoading(false);
            setExtractionProgress(null);
            return;
          }
          if (info.status === 'failed') {
            const rawErr = String(info.error || '');
            let msg;
            if (rawErr.includes('CACHE_EXPIRED') || rawErr.includes('SERVER_RESTARTED')) {
              msg = isArabic
                ? 'تم إعادة تشغيل السيرفر ومسح الملفات المؤقتة للمخططات. يرجى الضغط على "1. رفع المخططات" بالأعلى وإعادة رفع ملفات الـ PDF ثم تشغيل الاستخراج.'
                : 'Temporary drawing files were cleared after a server restart. Please click "1. Upload" above to re-upload your PDF drawings and run extraction again.';
            } else {
              msg = rawErr || (isArabic ? 'فشلت مهمة الاستخراج. يرجى المحاولة مرة أخرى.' : 'Extraction job failed. Please try again.');
            }
            const fatal = new Error(msg);
            fatal.isFatal = true;
            throw fatal;
          }

          if (info.progress !== undefined) setExtractionProgress(info.progress);
          if (info.status_text) setLoadingSubtext(info.status_text);
        } catch (pollErr) {
          if (pollErr?.isFatal) {
            throw pollErr;
          }
          consecutiveErrors += 1;
          if (consecutiveErrors >= 6) {
            throw new Error(
              isArabic
                ? 'فُقد الاتصال بالسيرفر أثناء الاستخراج. يرجى المحاولة مجدداً.'
                : 'Lost connection to server during extraction. Please try again.',
              { cause: pollErr }
            );
          }
        }
      }
      throw new Error(isArabic ? 'استغرق الاستخراج وقتاً طويلاً جداً. يرجى المحاولة مرة أخرى.' : 'Extraction took too long. Please try again.');
    } catch (err) {
      setMessage(`Error: ${err.message}`);
      setLoading(false);
      setExtractionProgress(null);
    }
  };

  // Step 4: Confirm parsed variables
  const handleConfirmDataSubmit = async (e) => {
    e.preventDefault();
    setLoading(true);
    setLoadingText(isArabic ? 'جاري حفظ التأكيد...' : 'Saving Verified Data...');
    setLoadingSubtext('');
    try {
      const res = await fetch(`${API_URL}/confirm`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'Authorization': `Bearer ${token}`
        },
        body: JSON.stringify({
          project_id: project.id,
          confirmed_data: confirmedData
        })
      });
      if (!res.ok) throw new Error('Failed to save confirmation data.');
      
      setCurrentStep(5);
      await saveActiveState(5);
    } catch (err) {
      alert(err.message);
    } finally {
      setLoading(false);
    }
  };

  // Step 5: Execute BOQ Calculation
  const handleRunCalculation = async (e) => {
    e.preventDefault();
    setLoading(true);
    setLoadingText(isArabic ? 'جاري الحساب الهندسي...' : 'Running Engineering Calculations...');
    setLoadingSubtext(isArabic ? 'نقوم الآن بتطبيق معادلات حصر الكميات وبناء جدول الكميات...' : 'Applying QS formulas and building the BOQ...');
    try {
      const res = await fetch(`${API_URL}/calculate`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'Authorization': `Bearer ${token}`
        },
        body: JSON.stringify({
          project_id: project.id,
          ...calcParams,
          // Send null (not "") for blank optional dims so backend never fabricates defaults
          excavation_depth: calcParams.excavation_depth === "" || calcParams.excavation_depth == null ? null : parseFloat(calcParams.excavation_depth),
          stair_room_area: calcParams.stair_room_area === "" || calcParams.stair_room_area == null ? null : parseFloat(calcParams.stair_room_area),
          stair_room_perimeter: calcParams.stair_room_perimeter === "" || calcParams.stair_room_perimeter == null ? null : parseFloat(calcParams.stair_room_perimeter),
          top_floor_is_stair_room: !!calcParams.top_floor_is_stair_room
        })
      });
      const text = await res.text();
      let data = null;
      if (text) {
        try { data = JSON.parse(text); } catch { /* ignore non-JSON body */ }
      }
      if (!res.ok) throw new Error(data?.detail || 'Calculation engine failed.');
      if (!data) throw new Error('Calculation engine returned an invalid response.');
      
      // Inject pricing columns if not present
      const pricedItems = data.boq_items.map(item => {
        if (item._is_header) return item;
        return {
          ...item,
          "Unit Price": item["Unit Price"] !== undefined ? parseFloat(item["Unit Price"]) : 0.0,
          "Total": item["Total"] !== undefined ? parseFloat(item["Total"]) : 0.0
        };
      });

      setBoqItems(pricedItems);
      setBoqMeta(data.boq_meta);
      setCurrentStep(6);
      await saveActiveState(6, { boq_items: pricedItems, boq_meta: data.boq_meta });
      await fetchBoqRevisions(project.id);
    } catch (err) {
      alert(err.message);
    } finally {
      setLoading(false);
    }
  };

  // Step 6: Review Pricing and quantities
  const handlePriceChange = (index, priceVal) => {
    const price = parseFloat(priceVal) || 0.0;
    setBoqItems(prev => {
      const updated = [...prev];
      const qty = parseFloat(updated[index]["Quantity"]) || 0.0;
      updated[index]["Unit Price"] = price;
      updated[index]["Total"] = qty * price;
      return updated;
    });
  };

  const handleQtyChange = (index, qtyVal) => {
    const qty = parseFloat(qtyVal);
    setBoqItems(prev => {
      const updated = [...prev];
      updated[index]["Quantity"] = isNaN(qty) ? 0 : qty;
      updated[index].has_error = false;   // a manual edit clears the calc-error flag
      const price = parseFloat(updated[index]["Unit Price"]) || 0.0;
      updated[index]["Total"] = (isNaN(qty) ? 0 : qty) * price;
      return updated;
    });
  };

  const handleSaveReview = async () => {
    setLoading(true);
    setLoadingText(isArabic ? 'جاري الحفظ...' : 'Saving Review...');
    try {
      const res = await fetch(`${API_URL}/review/save`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'Authorization': `Bearer ${token}`
        },
        body: JSON.stringify({
          project_id: project.id,
          boq_items: boqItems
        })
      });
      if (!res.ok) throw new Error('Failed to save quantities review.');
      
      setCurrentStep(8); // Proceed directly to download
      await saveActiveState(8);
      if (onProjectComplete) onProjectComplete();
    } catch (err) {
      alert(err.message);
    } finally {
      setLoading(false);
    }
  };

  // Exporters (authenticated fetch + Blob download so JWT never leaks in URL query params)
  const downloadAuthenticatedFile = async (endpoint, fallbackFilename) => {
    try {
      const res = await fetch(`${API_URL}${endpoint}?project_id=${project.id}`, {
        headers: { 'Authorization': `Bearer ${token}` }
      });
      if (!res.ok) {
        let errMsg = `Export failed (${res.status})`;
        try {
          const errJson = await res.json();
          if (errJson?.detail) errMsg = errJson.detail;
        } catch {
          // Ignore non-JSON error body
        }
        alert(errMsg);
        return;
      }
      const blob = await res.blob();
      let filename = fallbackFilename;
      const disp = res.headers.get('Content-Disposition') || '';
      const match = disp.match(/filename="?([^";]+)"?/i);
      if (match?.[1]) filename = match[1];
      const url = window.URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = filename;
      document.body.appendChild(link);
      link.click();
      link.remove();
      window.URL.revokeObjectURL(url);
      setShowFeedback(true);
    } catch (err) {
      alert(err.message);
    }
  };

  const downloadExcel = () => downloadAuthenticatedFile('/export/excel', `${project.name || 'Project'}_BOQ.xlsx`);
  const downloadPDF = () => downloadAuthenticatedFile('/export/pdf', `${project.name || 'Project'}_BOQ.pdf`);

  // UI Helpers
  const stepIcons = {
    1: <Upload size={16} />,
    2: <Layers size={16} />,
    3: <Play size={16} />,
    4: <Check size={16} />,
    5: <Layers size={16} />,
    6: <FileText size={16} />,
    8: <FileSpreadsheet size={16} />
  };

  const stepLabels = {
    1: { en: 'Upload', ar: 'رفع المخططات' },
    2: { en: 'Classify', ar: 'تصنيف الصفحات' },
    3: { en: 'Extract', ar: 'استخراج بالذكاء' },
    4: { en: 'Confirm', ar: 'تأكيد الحقول' },
    5: { en: 'Equations', ar: 'تطبيق المعادلات' },
    6: { en: 'Review BOQ', ar: 'مراجعة الأسعار' },
    8: { en: 'Download', ar: 'تحميل التقارير' }
  };

  const effectiveStep = currentStep === 7 ? 8 : currentStep;

  return (
    <div style={{ position: 'relative', width: '100%', minHeight: '100vh', display: 'flex', flexDirection: 'column' }}>
      <LoadingOverlay 
        isLoading={loading} 
        text={loadingText} 
        subtext={loadingSubtext}
        progress={extractionProgress}
        isArabic={isArabic} 
      />
      
      <div style={{ display: 'flex', flexDirection: 'column', minHeight: '100vh', direction: isArabic ? 'rtl' : 'ltr', textAlign: isArabic ? 'right' : 'left' }}>
      
      {/* 7-Step Header Indicator (maps to backend steps 1-6 and 8) */}
      <div className="glass-panel" style={{ margin: '20px 30px 18px', padding: '10px 12px', display: 'flex', justifyContent: 'space-between', gap: '6px', overflowX: 'auto' }}>
        {[1, 2, 3, 4, 5, 6, 8].map((num, idx) => {
          const isActive = num === effectiveStep;
          const isDone = num < effectiveStep;
          const canJumpBack = isDone && effectiveStep < 8;
          return (
            <div
              key={num}
              onClick={() => canJumpBack && setCurrentStep(num)}
              style={{
                flex: 1,
                minWidth: '92px',
                padding: '8px 8px',
                borderRadius: '6px',
                textAlign: 'center',
                background: isActive ? 'var(--primary)' : isDone ? 'var(--bg-elevated)' : 'transparent',
                border: isActive ? '1px solid var(--primary)' : isDone ? '1px solid var(--border-strong)' : '1px solid transparent',
                color: isActive ? '#ffffff' : isDone ? 'var(--success)' : 'var(--text-muted)',
                cursor: canJumpBack ? 'pointer' : 'default',
                display: 'flex',
                flexDirection: 'column',
                alignItems: 'center',
                gap: '3px',
                transition: 'background-color 0.15s ease, border-color 0.15s ease, color 0.15s ease'
              }}
            >
              <div style={{ display: 'flex', alignItems: 'center', gap: '5px' }}>
                {isDone ? <CheckCircle size={13} /> : stepIcons[num]}
                <span className="mono" style={{ fontSize: '0.74rem', fontWeight: 600 }}>0{idx + 1}</span>
              </div>
              <span style={{ fontSize: '0.72rem', fontWeight: isActive ? 600 : 500, display: 'block', whiteSpace: 'nowrap', color: isActive ? '#ffffff' : isDone ? 'var(--text-primary)' : 'var(--text-muted)' }}>
                {isArabic ? stepLabels[num].ar : stepLabels[num].en}
              </span>
            </div>
          );
        })}
      </div>

      {message && (
        <div style={{
          margin: '0 30px 20px',
          padding: '14px 18px',
          backgroundColor: message.startsWith('Error:') ? 'rgba(239,68,68,0.12)' : 'rgba(59,130,246,0.1)',
          border: message.startsWith('Error:') ? '1px solid rgba(239,68,68,0.4)' : '1px solid rgba(59,130,246,0.25)',
          color: message.startsWith('Error:') ? '#fca5a5' : 'var(--primary)',
          borderRadius: '10px',
          fontSize: '0.92rem',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          gap: '12px',
          flexWrap: 'wrap',
        }}>
          <span>{message}</span>
          {message.startsWith('Error:') && currentStep >= 2 && (
            <button
              type="button"
              onClick={() => { setMessage(''); setCurrentStep(1); }}
              style={{
                padding: '6px 14px',
                borderRadius: '8px',
                border: '1px solid rgba(239,68,68,0.5)',
                background: 'rgba(239,68,68,0.2)',
                color: '#fff',
                fontWeight: 600,
                cursor: 'pointer',
                fontSize: '0.82rem',
              }}
            >
              {isArabic ? 'العودة للخطوة 1 (إعادة الرفع)' : 'Back to Step 1 (Re-upload)'}
            </button>
          )}
        </div>
      )}

        {/* Steps Content Area */}
      <div style={{ flex: 1, padding: '0 30px 30px' }}>
        {currentStep === 1 && (
          <UploadStep
            strFiles={strFiles}
            setStrFiles={setStrFiles}
            archFiles={archFiles}
            setArchFiles={setArchFiles}
            dxfFiles={dxfFiles}
            setDxfFiles={setDxfFiles}
            loading={loading}
            handleUpload={handleUpload}
            isArabic={isArabic}
          />
        )}
        {currentStep === 2 && (
          <ClassifyStep
            classifiedPages={classifiedPages}
            setClassifiedPages={setClassifiedPages}
            selectedPageIndex={selectedPageIndex}
            setSelectedPageIndex={setSelectedPageIndex}
            zoom={zoom}
            setZoom={setZoom}
            isArabic={isArabic}
            handleSaveClassifications={handleSaveClassifications}
            loading={loading}
          />
        )}
        {currentStep === 3 && (
          <ExtractStep
            loading={loading}
            isArabic={isArabic}
            handleRunExtraction={handleRunExtraction}
          />
        )}
        {(currentStep === 4 || currentStep === 5) && (
          <VerifyStep
            currentStep={currentStep}
            confirmedData={confirmedData}
            sanityWarnings={sanityWarnings}
            updateConfirmedField={updateConfirmedField}
            updateOpeningField={updateOpeningField}
            renderSourceBadge={renderSourceBadge}
            extractionResults={extractionResults}
            hasEstimates={hasEstimates}
            acknowledgedEstimates={acknowledgedEstimates}
            setAcknowledgedEstimates={setAcknowledgedEstimates}
            handleConfirmDataSubmit={handleConfirmDataSubmit}
            calcParams={calcParams}
            setCalcParams={setCalcParams}
            handleRunCalculation={handleRunCalculation}
            loading={loading}
            isArabic={isArabic}
          />
        )}
        {effectiveStep >= 6 && (
          <BoqStep
            currentStep={effectiveStep}
            boqMeta={boqMeta}
            boqItems={boqItems}
            boqRevisions={boqRevisions}
            onRestoreRevision={handleRestoreRevision}
            handlePriceChange={handlePriceChange}
            handleQtyChange={handleQtyChange}
            handleSaveReview={handleSaveReview}
            setCurrentStep={setCurrentStep}
            downloadExcel={downloadExcel}
            downloadPDF={downloadPDF}
            onNavigate={onNavigate}
            isArabic={isArabic}
          />
        )}
      </div>
      
      <FeedbackModal 
        isOpen={showFeedback} 
        onClose={() => setShowFeedback(false)} 
        toolName="QTO Workflow" 
        projectName={project ? project.name : ''} 
        isArabic={isArabic} 
      />
    </div>
    </div>
  );
}
