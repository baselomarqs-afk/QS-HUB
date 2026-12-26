import ReactDOM from 'react-dom';

export default function LoadingOverlay({ isLoading, text, subtext, progress, isArabic }) {
  if (!isLoading) return null;

  const hasProgress = progress !== null && progress !== undefined;
  const clamped = hasProgress ? Math.max(0, Math.min(100, Math.round(progress))) : 0;

  return ReactDOM.createPortal(
    <div style={{
      position: 'fixed',
      inset: 0,
      backgroundColor: 'rgba(13, 15, 18, 0.72)',
      display: 'flex',
      justifyContent: 'center',
      alignItems: 'center',
      padding: '20px',
      zIndex: 999999,
      fontFamily: 'var(--font-main)',
      direction: isArabic ? 'rtl' : 'ltr'
    }}>
      <style>
        {`
          @keyframes qshub-indeterminate {
            0% { transform: translateX(-100%); }
            100% { transform: translateX(350%); }
          }
        `}
      </style>

      <div style={{
        width: '100%',
        maxWidth: '420px',
        backgroundColor: 'var(--bg-secondary)',
        border: '1px solid var(--border-strong)',
        borderRadius: '8px',
        padding: '24px 26px',
        boxShadow: 'var(--shadow-premium)',
        color: 'var(--text-primary)'
      }}>
        <div style={{
          display: 'flex',
          alignItems: 'flex-start',
          justifyContent: 'space-between',
          gap: '12px',
          marginBottom: '12px'
        }}>
          <div style={{ display: 'flex', alignItems: 'flex-start', gap: '10px', minWidth: 0, flex: 1 }}>
            <div
              className="spin-anim"
              style={{
                width: '16px',
                height: '16px',
                marginTop: '3px',
                border: '2px solid var(--border-strong)',
                borderTopColor: 'var(--primary)',
                borderRadius: '50%',
                flexShrink: 0
              }}
            />
            <h3 style={{
              fontSize: '0.96rem',
              fontWeight: 600,
              lineHeight: 1.38,
              margin: 0,
              color: 'var(--text-primary)',
              display: '-webkit-box',
              WebkitLineClamp: 2,
              WebkitBoxOrient: 'vertical',
              overflow: 'hidden',
              wordBreak: 'break-word'
            }}>
              {text || (isArabic ? 'جاري المعالجة...' : 'Processing...')}
            </h3>
          </div>

          {hasProgress && (
            <span className="mono" style={{
              fontSize: '0.84rem',
              fontWeight: 600,
              lineHeight: 1.4,
              color: 'var(--text-primary)',
              flexShrink: 0
            }}>
              {clamped}%
            </span>
          )}
        </div>

        <div style={{
          width: '100%',
          height: '4px',
          backgroundColor: 'var(--bg-elevated)',
          borderRadius: '2px',
          overflow: 'hidden',
          position: 'relative',
          marginBottom: subtext ? '12px' : 0
        }}>
          {hasProgress ? (
            <div style={{
              height: '100%',
              width: `${clamped}%`,
              backgroundColor: 'var(--primary)',
              transition: 'width 0.3s ease-out'
            }} />
          ) : (
            <div style={{
              height: '100%',
              width: '32%',
              backgroundColor: 'var(--primary)',
              animation: 'qshub-indeterminate 1.4s ease-in-out infinite'
            }} />
          )}
        </div>

        {subtext && (
          <p style={{
            fontSize: '0.82rem',
            color: 'var(--text-secondary)',
            margin: 0,
            lineHeight: 1.5
          }}>
            {subtext}
          </p>
        )}
      </div>
    </div>,
    document.body
  );
}
