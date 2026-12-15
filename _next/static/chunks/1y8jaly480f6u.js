(globalThis.TURBOPACK||(globalThis.TURBOPACK=[])).push(["object"==typeof document?document.currentScript:void 0,81477,e=>{"use strict";var i=e.i(58295);e.i(91577);var t=e.i(92423),r=(0,i.p)((e,i)=>{let r;return"sandbox"===i&&(r=(0,t.f)("#i"+e)),("sandbox"===i?(0,t.f)(r.nodes()[0].contentDocument.body):(0,t.f)("body")).select(`[id="${e}"]`)},"getDiagramElement");e.s(["f",0,r])},93936,e=>{"use strict";var i=(0,e.i(58295).p)(()=>`
  /* Font Awesome icon styling - consolidated */
  .label-icon {
    display: inline-block;
    height: 1em;
    overflow: visible;
    vertical-align: -0.125em;
  }
  
  .node .label-icon path {
    fill: currentColor;
    stroke: revert;
    stroke-width: revert;
  }
`,"getIconStyles");e.s(["f",0,i])},18445,e=>{"use strict";var i=e.i(49114),t=e.i(58295),r=(0,t.p)((e,r,a,l)=>{e.attr("class",a);let{width:n,height:c,x:d,y:u}=o(e,r);(0,i.m)(e,c,n,l);let g=s(d,u,n,c,r);e.attr("viewBox",g),t.d.debug(`viewBox configured: ${g} with padding: ${r}`)},"setupViewPortForSVG"),o=(0,t.p)((e,i)=>{let t=e.node()?.getBBox()||{width:0,height:0,x:0,y:0};return{width:t.width+2*i,height:t.height+2*i,x:t.x,y:t.y}},"calculateDimensionsWithPadding"),s=(0,t.p)((e,i,t,r,o)=>`${e-o} ${i-o} ${t} ${r}`,"createViewBox");e.s(["f",0,r])},72162,e=>{"use strict";var i=e.i(81870);e.i(93936),e.i(81477),e.i(18445),e.i(2318),e.i(1972),e.i(99154),e.i(62485),e.i(79685),e.i(52545),e.i(33055),e.i(44836),e.i(49114);var t=e.i(58295),r={parser:i.b,get db(){return new i.L},renderer:i.i,styles:i.v,init:(0,t.p)(e=>{e.class||(e.class={}),e.class.arrowMarkerAbsolute=e.arrowMarkerAbsolute},"init")};e.s(["diagram",0,r])}]);