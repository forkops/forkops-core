// Compact design-token CSS for ForkOps viz-engine, idempotently injected once per document.

const TOK = {
  K: 'var(--ink,#0C0E12)',
  M: 'var(--muted,#5C5F66)',
  L: 'var(--line,#D6D3CB)',
  S: 'var(--surface,#F6F5F1)',
  G: 'var(--grid,#E7E5DF)',
  B: 'var(--bad,#BE260B)',
  D: '1px solid var(--line,#D6D3CB)',
  R: 'border-radius:4px',
  N: 'var(--font-sans,sans-serif)',
  F: 'display:inline-flex;align-items:center',
  A: 'background:',
  C: 'color:',
  P: 'padding:',
  Z: 'font-size:',
  W: 'font-weight:',
  H: 'line-height:',
  Q: 'font-variant-numeric:tabular-nums',
  V: 'display:flex;flex-direction:column',
  X: '.fv-',
  I: 'border-radius:',
  O: 'border-left-color:',
  U: 'margin-bottom:',
  T: 'margin-top:',
  Y: 'font-family:',
  E: 'display:inline-flex',
  J: 'var(--good,#007240)',
  a: 'var(--moderate,#BA8200)',
  b: 'border-bottom:',
  c: 'cursor:pointer',
  d: 'rgba(12,14,18,.03)',
  e: 'var(--bad-tint,#FFDDD9)',
  w: 'white-space:nowrap',
  o: 'overflow:hidden',
  t: 'text-align:',
  g: 'display:grid;grid-template-columns:',
  f: 'border-color:',
  m: 'min-width:',
  r: 'appearance:none;border:',
  h: 'max-width:260px',
  j: '1px solid ',
  k: 'flex-wrap:wrap',
  l: '.fv-table',
  q: '.fv-kpi-',
  p: 'pointer-events:none',
  s: 'stroke-width:',
  v: 'transparent',
  u: 'transition:opacity .12s ease',
  i: 'border:',
  n: 'opacity:',
  x: 'display:',
  y: 'stroke:',
  z: 'height:',
  0: 'width:',
  1: 'margin',
  2: 'align-items:',
  3: 'gap:',
  4: 'var(--radius-md,8px)',
  5: 'rgba(12,14,18,.',
  6: 'inherit',
  7: 'border-top:',
  8: 'border-right:',
  9: 'text-overflow:',
};

export const VIZ_CSS = (
  '~Xcanvas{container-type:inline-size}'
  + '~Xgrid{~grepeat(12,minmax(0,1fr));~314px;~2stretch}'
  + '~Xblock{position:relative;~A~S;~C~K;~i~D;~I~4;~P16px 18px;~V;~312px;~m0;box-sizing:border-box;~Y~N}'
  + '@container(max-width:560px){~Xgrid{grid-template-columns:1fr}~Xblock{grid-column:span 1!important}}'
  + '@media(max-width:560px){~Xgrid{grid-template-columns:1fr}~Xblock{grid-column:span 1!important}}'
  + '~Xhead,~Xactions,~Xcontrols,~Xctrl-group,~Xlegend,~Xtable-bar,~Xbar-cell,~Xpager,~Xerror-actions{~xflex;~2center}'
  + '~Xhead,~Xactions,~Xcontrols,~Xlegend,~Xtable-bar,~Xerror-actions{~k}'
  + '~Xhead,~Xtable-bar,~Xpager{justify-content:space-between}'
  + '~Xhead{~2flex-start;~310px}'
  + '~Xtitle{~1:0;~Z15px;~W600;~H20px}'
  + '~Xsub{~1:3px 0 0;~Z12px;~H17px;~C~M;text-wrap:pretty}'
  + '~Xactions{~36px;~1-left:auto}'
  + '~Xcollapse-btn{~P3px 8px;~Z11px;~H14px;~C~M}'
  + '~Xcollapse-btn:hover{~C~K;~f~K}'
  + '~Xblock.is-collapsed{~30;align-self:start}'
  + '~Xblock.is-collapsed ~Xbody{~xnone}'
  + '~Xbody{position:relative;flex:1;~m0}'
  + '~Xblock.is-callout-flush{~P0;~i0;~A~v}'
  + '~Xsvg{~xblock;~0100%;~zauto;~o;~Y~6;user-select:none}'
  + '~Xaxis-text{~Y~N;~Z11px;fill:~M}'
  + '~Xlabel-text{~Z11px;fill:~K}'
  + '~Xgrid-line{~y~G;~s1}'
  + '~Xref-line{~y~K;~s1.5;stroke-dasharray:4 3}'
  + '~Xmark{~c;~u}'
  + '~Xsvg.has-hover ~Xmark:not(.is-hovered){~n.28}'
  + '~Xmark.is-hovered{~n1}'
  + '~Xmark:focus-visible{outline:2px solid ~K;outline-offset:1px}'
  + '~Xaxis-title{~Z11px;fill:~M;~W500}'
  + '~Xxhair{~y~K;~s1;stroke-dasharray:2 3;~n.3;~p}'
  + '~Xhover-ring{fill:none;~y~K;~s2;~p}'
  + '~Xmed-pill{fill:~S;~y~L;~s1}'
  + '~Xmed-txt{~Z10px;fill:~M;~W500;~p}'
  + '~Xscrub-strip{~c}'
  + '~Xtarget-halo{~y~S;~s4.5;stroke-linecap:round;~p}'
  + '~Xtarget-tick{~y~K;~s2.2;stroke-linecap:round;~p}'
  + '~Xstack-total{~W600;fill:~K}'
  + '~Xbar-val{paint-order:stroke;~y~S;~s4px;stroke-linejoin:round;~p}'
  + '~Xzero-line{~y~K;~s1.25;~n.45;~p}'
  + '~Xcolor-legend{~F;~36px;~T10px;~Z11px;~C~M;~Q}'
  + '~Xcolor-ramp{~E;~I3px;~o;~i~D}'
  + '~Xcolor-stop{~018px;~z8px;~xblock}'
  + '~Xaxis-text.is-axis-hl,~Xlabel-text.is-axis-hl{fill:~K;~W700}'
  + '~Xrow-label-cf{~c}~Xrow-label-cf:hover{fill:~K;~W600}'
  + '~Xheat-cell.is-hovered{~y~K;~s1.5}'
  + '~l tr~Xrow-clickable{~c}'
  + '~l tr~Xrow-clickable:hover td{~A~504)}'
  + '~l tr~Xrow-clickable.is-cf-active td{~A~508);~W600}'
  + '~Xspark-cell{~H0}'
  + 'svg~Xspark{~xinline-block;~080px;~z20px;vertical-align:middle}'
  + '~Xspark-cell svg~Xspark{~072px;~z18px}'
  + '~Xbrush-box{fill:~508);~y~K;~s1;stroke-dasharray:3 2;~p}'
  + '~Xsvg.has-brush ~Xmark:not(.is-brushed):not(.is-hovered){~n.22}'
  + '~Xmark.is-brushed{~y~K;~s2;~n1}'
  + '~Xbrush-bar{~F;~38px;~T6px;~Z11.5px;~C~M;~Q}'
  + '~Xtooltip{position:absolute;z-index:50;~p;~A~K;~C~S;~P8px 11px;~I6px;~Z12px;~H17px;max-~0min(340px,calc(100% - 16px));box-shadow:0 6px 18px #0c0e1238;overflow-wrap:break-word}'
  + '.low-sample{~n.72}'
  + '~Xlow-sample-note{~Z11px;~C~M;~T6px}'
  + '~Xtooltip[hidden]{~xnone!important}'
  + '~Xtooltip-row{~Q}'
  + '~Xtooltip-row:first-child{~W600;~U2px}'
  + '~Xcontrols{~312px;~U10px}'
  + '~Xctrl-group,~Xbar-cell{~36px}'
  + '~Xctrl-label,~qlbl,~qdelta,~Xpager,~Xerror-hint{~Z12px;~C~M}'
  + '~Xctrl-label,~qlbl,~qdelta{~W500}'
  + '~Xseg{~E;~i~D;~R;~o;~A~S}'
  + '~Xpills{~E;~36px;~k}'
  + '~Xbtn{~r~D;~A~S;~C~K;font:500 12px/16px ~6;~P5px 10px;~R;~c}'
  + '~Xseg ~Xbtn{~i0;~8~D;~I0}'
  + '~Xseg ~Xbtn:last-child{~80}'
  + '~Xbtn[aria-pressed="true"],~Xbtn.is-active{~A~K;~C~S;~f~K}'
  + '~Xbtn:disabled{~n.45;cursor:default}'
  + '~Xselect,~Xsearch{~i~D;~C~K;font:12px ~6;~R}'
  + '~Xselect{~A~S;~P5px 8px}'
  + '.cross-filter-pill{~F;~38px;~P4px 10px;~U10px;~I999px;~A~K;~C~S;~Z12px;~W500}'
  + '.cross-filter-pill button,~l th button{~r0;~Atransparent;~C~6;~c}'
  + '.cross-filter-pill button{~Z13px;~H1;~P0 2px}'
  + '~qstrip{~grepeat(auto-fit,minmax(155px,1fr));~312px}'
  + '~qtile{~tleft;~A~S;~i~D;~I~4;~P14px 16px;~V;justify-content:space-between;~310px;~m0;~C~6;~Y~6}'
  + '~qlbl{~Z11.5px;~H15px;text-wrap:balance;~1-bottom:auto}'
  + '~qfoot{~V;~33px;~m0}'
  + '~qdelta{~Z11.5px;~H15px}'
  + '~qspacer{~Z11.5px;~H15px;visibility:hidden;user-select:none}'
  + 'button~qtile{~c}button~qtile:hover{~f~K}'
  + '~qval{~Y~N;~Z24px;~H28px;~W600;letter-spacing:-.02em;~Q;overflow-wrap:anywhere}'
  + '~Xtone-good{~C~J}~Xtone-moderate,~Xtone-warn{~C~a}~Xtone-bad{~C~B}'
  + '~Xlegend{~36px 10px;~Z11.5px;~C~M;~T6px}'
  + '~Xlegend.is-top{~T0;~U8px}'
  + '~Xlegend-item{~F;~35px}'
  + '~Xlegend-btn{~r~j~v;~A~v;~C~K;~F;~35px;~P3px 7px;~R;font:400 11.5px/15px ~6;~c;~u}'
  + '~Xlegend-btn:hover{~A~G;~f~L}'
  + '~Xlegend-btn[aria-pressed="false"]{~n.42;text-decoration:line-through}'
  + '~Xlegend-cnt{~C~M;~Q}'
  + '~Xswatch{~09px;~z9px;~I50%;~xinline-block;flex-shrink:0}'
  + '~l-bar{~38px;~U8px}'
  + '~Xsearch{~Avar(--elevated,#fff);~P5px 9px;~m180px}'
  + '~l-wrap{overflow-x:auto}'
  + '~l{~0100%;border-collapse:collapse;~Z13px;~Q}'
  + '~l th{~tleft;~b~D;~P6px 8px;~W600;~C~M;~Z12px;~w}'
  + '~l th button{font:~6;~P0;~F;~34px}'
  + '~l th~Xnum{~tright}'
  + '~l td{~P6px 8px;~b~j~G}'
  + '~Xcell-trunc{~h;~o;~9ellipsis;~w}'
  + '~l tr~Xsummary-row td{~W600;~72px solid ~L;~A~d}'
  + '~Xnum{~Y~N;~tright}'
  + '~Xbadge{~xinline-block;~P2px 7px;~I999px;~Z11px;~W500;~A~G}'
  + '~Xbar-track{flex:1;~m48px;~z6px;~A~G;~I3px;~o}'
  + '~Xbar-fill{~z100%;~A~K}'
  + '~Xpager{~38px;~T8px}'
  + '~Xcallout{~P12px 14px;~I~4;~i~D;border-left:3px solid ~K;~A~d;~Z13px;~H20px}'
  + '~Xcallout.is-good{~f#00724038;~O~J;~A#0072400f}'
  + '~Xcallout.is-moderate,~Xcallout.is-warn{~f#ba820047;~O~a;~A#ba820012}'
  + '~Xcallout.is-bad{~f#be260b3d;~O~B;~A#be260b0f}'
  + '~Xempty{~P20px 12px;~tcenter;~C~M;~Z13px}'
  + '~Xerror{~P12px;~i~j~B;~R;~A~e;~V;~38px;~Z13px}'
  + '~Xerror-actions{~38px}'
  + 'a.deal-link{~C~6;text-decoration:underline;text-underline-offset:2px;~W500}'
  + '~Xdensity-compact{~P10px 12px;~38px}~Xdensity-compact ~l :is(th,td){~P4px 6px;~Z12px}~Xdensity-compact ~qtile{~P10px 12px;~36px}'
  + '~Xdensity-spacious{~P22px 24px;~316px}~Xdensity-spacious ~l :is(th,td){~P9px 10px}'
  + '~Xcompanion-table{~T12px;padding-top:10px;~7~D}'
  + '.ctx-flip-row{~xflex;~33px;~P2px 6px 5px;~k}.ctx-flip-btn{~r~D;~A~S;~C~M;~P2px 7px;~I3px;~Z11px;~W500;~c}.ctx-flip-btn:hover{~C~K;~f~K}.ctx-flip-btn.is-active{~A~K;~C~S;~f~K}'
).replace(/~([A-Za-z0-9])/g, (_, k) => TOK[k]);

export function ensureVizStyles(doc) {
  if (!doc || typeof doc.getElementById !== 'function') return;
  if (doc.getElementById('forkops-viz-css')) return;
  const style = doc.createElement('style');
  style.id = 'forkops-viz-css';
  style.textContent = VIZ_CSS;
  const parent = doc.head || doc.documentElement || doc.body;
  if (parent) parent.appendChild(style);
}
