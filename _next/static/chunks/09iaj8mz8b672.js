(globalThis.TURBOPACK||(globalThis.TURBOPACK=[])).push(["object"==typeof document?document.currentScript:void 0,20405,e=>{"use strict";var t=e.i(5843),i=e.i(17279);e.s(["f",0,(e,o)=>t.f.lang.round(i.f.parse(e)[o])],20405)},81477,e=>{"use strict";var t=e.i(58295);e.i(91577);var i=e.i(92423),o=(0,t.p)((e,t)=>{let o;return"sandbox"===t&&(o=(0,i.f)("#i"+e)),("sandbox"===t?(0,i.f)(o.nodes()[0].contentDocument.body):(0,i.f)("body")).select(`[id="${e}"]`)},"getDiagramElement");e.s(["f",0,o])},93936,e=>{"use strict";var t=(0,e.i(58295).p)(()=>`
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
`,"getIconStyles");e.s(["f",0,t])},18445,e=>{"use strict";var t=e.i(49114),i=e.i(58295),o=(0,i.p)((e,o,n,l)=>{e.attr("class",n);let{width:a,height:d,x:c,y:h}=r(e,o);(0,t.m)(e,d,a,l);let g=s(c,h,a,d,o);e.attr("viewBox",g),i.d.debug(`viewBox configured: ${g} with padding: ${o}`)},"setupViewPortForSVG"),r=(0,i.p)((e,t)=>{let i=e.node()?.getBBox()||{width:0,height:0,x:0,y:0};return{width:i.width+2*t,height:i.height+2*t,x:i.x,y:i.y}},"calculateDimensionsWithPadding"),s=(0,i.p)((e,t,i,o,r)=>`${e-r} ${t-r} ${i} ${o}`,"createViewBox");e.s(["f",0,o])}]);