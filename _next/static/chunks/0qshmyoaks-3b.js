(globalThis.TURBOPACK||(globalThis.TURBOPACK=[])).push(["object"==typeof document?document.currentScript:void 0,6511,t=>{"use strict";var e=t.i(59683),i=t.i(24885),n=t.i(99518);function r(t){return t.innerRadius}function a(t){return t.outerRadius}function s(t){return t.startAngle}function l(t){return t.endAngle}function o(t){return t&&t.padAngle}function c(t,e,n,r,a,s,l){var o=t-n,c=e-r,h=(l?s:-s)/(0,i.N)(o*o+c*c),p=h*c,u=-h*o,y=t+p,d=e+u,f=n+p,g=r+u,x=(y+f)/2,m=(d+g)/2,k=f-y,_=g-d,b=k*k+_*_,v=a-s,w=y*g-f*d,$=(_<0?-1:1)*(0,i.N)((0,i.y)(0,v*v*b-w*w)),T=(w*_-k*$)/b,A=(-w*k-_*$)/b,M=(w*_+k*$)/b,S=(-w*k+_*$)/b,E=T-x,C=A-m,I=M-x,P=S-m;return E*E+C*C>I*I+P*P&&(T=M,A=S),{cx:T,cy:A,x01:-p,y01:-u,x11:T*(a/v-1),y11:A*(a/v-1)}}t.s(["f",0,function(){var t=r,h=a,p=(0,e.f)(0),u=null,y=s,d=l,f=o,g=null,x=(0,n.f)(m);function m(){var e,n,r=+t.apply(this,arguments),a=+h.apply(this,arguments),s=y.apply(this,arguments)-i.Z,l=d.apply(this,arguments)-i.Z,o=(0,i.h)(l-s),m=l>s;if(g||(g=e=x()),a<r&&(n=a,a=r,r=n),a>i.n)if(o>i.P-i.n)g.moveTo(a*(0,i.A)(s),a*(0,i.O)(s)),g.arc(0,0,a,s,l,!m),r>i.n&&(g.moveTo(r*(0,i.A)(l),r*(0,i.O)(l)),g.arc(0,0,r,l,s,m));else{var k,_,b=s,v=l,w=s,$=l,T=o,A=o,M=f.apply(this,arguments)/2,S=M>i.n&&(u?+u.apply(this,arguments):(0,i.N)(r*r+a*a)),E=(0,i.t)((0,i.h)(a-r)/2,+p.apply(this,arguments)),C=E,I=E;if(S>i.n){var P=(0,i._)(S/r*(0,i.O)(M)),j=(0,i._)(S/a*(0,i.O)(M));(T-=2*P)>i.n?(P*=m?1:-1,w+=P,$-=P):(T=0,w=$=(s+l)/2),(A-=2*j)>i.n?(j*=m?1:-1,b+=j,v-=j):(A=0,b=v=(s+l)/2)}var O=a*(0,i.A)(b),R=a*(0,i.O)(b),F=r*(0,i.A)($),N=r*(0,i.O)($);if(E>i.n){var V,B=a*(0,i.A)(v),z=a*(0,i.O)(v),D=r*(0,i.A)(w),L=r*(0,i.O)(w);if(o<i.Y)if(V=function(t,e,n,r,a,s,l,o){var c=n-t,h=r-e,p=l-a,u=o-s,y=u*c-p*h;if(!(y*y<i.n))return y=(p*(e-s)-u*(t-a))/y,[t+y*c,e+y*h]}(O,R,D,L,B,z,F,N)){var Y=O-V[0],U=R-V[1],W=B-V[0],q=z-V[1],K=1/(0,i.O)((0,i.k)((Y*W+U*q)/((0,i.N)(Y*Y+U*U)*(0,i.N)(W*W+q*q)))/2),X=(0,i.N)(V[0]*V[0]+V[1]*V[1]);C=(0,i.t)(E,(r-X)/(K-1)),I=(0,i.t)(E,(a-X)/(K+1))}else C=I=0}A>i.n?I>i.n?(k=c(D,L,O,R,a,I,m),_=c(B,z,F,N,a,I,m),g.moveTo(k.cx+k.x01,k.cy+k.y01),I<E?g.arc(k.cx,k.cy,I,(0,i.i)(k.y01,k.x01),(0,i.i)(_.y01,_.x01),!m):(g.arc(k.cx,k.cy,I,(0,i.i)(k.y01,k.x01),(0,i.i)(k.y11,k.x11),!m),g.arc(0,0,a,(0,i.i)(k.cy+k.y11,k.cx+k.x11),(0,i.i)(_.cy+_.y11,_.cx+_.x11),!m),g.arc(_.cx,_.cy,I,(0,i.i)(_.y11,_.x11),(0,i.i)(_.y01,_.x01),!m))):(g.moveTo(O,R),g.arc(0,0,a,b,v,!m)):g.moveTo(O,R),r>i.n&&T>i.n?C>i.n?(k=c(F,N,B,z,r,-C,m),_=c(O,R,D,L,r,-C,m),g.lineTo(k.cx+k.x01,k.cy+k.y01),C<E?g.arc(k.cx,k.cy,C,(0,i.i)(k.y01,k.x01),(0,i.i)(_.y01,_.x01),!m):(g.arc(k.cx,k.cy,C,(0,i.i)(k.y01,k.x01),(0,i.i)(k.y11,k.x11),!m),g.arc(0,0,r,(0,i.i)(k.cy+k.y11,k.cx+k.x11),(0,i.i)(_.cy+_.y11,_.cx+_.x11),m),g.arc(_.cx,_.cy,C,(0,i.i)(_.y11,_.x11),(0,i.i)(_.y01,_.x01),!m))):g.arc(0,0,r,$,w,m):g.lineTo(F,N)}else g.moveTo(0,0);if(g.closePath(),e)return g=null,e+""||null}return m.centroid=function(){var e=(+t.apply(this,arguments)+ +h.apply(this,arguments))/2,n=(+y.apply(this,arguments)+ +d.apply(this,arguments))/2-i.Y/2;return[(0,i.A)(n)*e,(0,i.O)(n)*e]},m.innerRadius=function(i){return arguments.length?(t="function"==typeof i?i:(0,e.f)(+i),m):t},m.outerRadius=function(t){return arguments.length?(h="function"==typeof t?t:(0,e.f)(+t),m):h},m.cornerRadius=function(t){return arguments.length?(p="function"==typeof t?t:(0,e.f)(+t),m):p},m.padRadius=function(t){return arguments.length?(u=null==t?null:"function"==typeof t?t:(0,e.f)(+t),m):u},m.startAngle=function(t){return arguments.length?(y="function"==typeof t?t:(0,e.f)(+t),m):y},m.endAngle=function(t){return arguments.length?(d="function"==typeof t?t:(0,e.f)(+t),m):d},m.padAngle=function(t){return arguments.length?(f="function"==typeof t?t:(0,e.f)(+t),m):f},m.context=function(t){return arguments.length?(g=null==t?null:t,m):g},m}],6511)},93936,t=>{"use strict";var e=(0,t.i(58295).p)(()=>`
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
`,"getIconStyles");t.s(["f",0,e])},69158,t=>{"use strict";var e=t.i(49114),i=t.i(58295),n=t.i(93890),r=(0,i.p)((t,e)=>{let i=t.append("rect");if(i.attr("x",e.x),i.attr("y",e.y),i.attr("fill",e.fill),i.attr("stroke",e.stroke),i.attr("width",e.width),i.attr("height",e.height),e.name&&i.attr("name",e.name),e.rx&&i.attr("rx",e.rx),e.ry&&i.attr("ry",e.ry),void 0!==e.attrs)for(let t in e.attrs)i.attr(t,e.attrs[t]);return e.class&&i.attr("class",e.class),i},"drawRect"),a=(0,i.p)((t,e)=>{r(t,{x:e.startx,y:e.starty,width:e.stopx-e.startx,height:e.stopy-e.starty,fill:e.fill,stroke:e.stroke,class:"rect"}).lower()},"drawBackgroundRect"),s=(0,i.p)((t,i)=>{let n=i.text.replace(e.g," "),r=t.append("text");r.attr("x",i.x),r.attr("y",i.y),r.attr("class","legend"),r.style("text-anchor",i.anchor),i.class&&r.attr("class",i.class);let a=r.append("tspan");return a.attr("x",i.x+2*i.textMargin),a.text(n),r},"drawText"),l=(0,i.p)((t,e,i,r)=>{let a=t.append("image");a.attr("x",e),a.attr("y",i);let s=(0,n.sanitizeUrl)(r);a.attr("xlink:href",s)},"drawImage"),o=(0,i.p)((t,e,i,r)=>{let a=t.append("use");a.attr("x",e),a.attr("y",i);let s=(0,n.sanitizeUrl)(r);a.attr("xlink:href",`#${s}`)},"drawEmbeddedImage"),c=(0,i.p)(()=>({x:0,y:0,width:100,height:100,fill:"#EDF2AE",stroke:"#666",anchor:"start",rx:0,ry:0}),"getNoteRect"),h=(0,i.p)(()=>({x:0,y:0,width:100,height:100,"text-anchor":"start",style:"#666",textMargin:0,rx:0,ry:0,tspan:!0}),"getTextObj");t.s(["Z",0,a,"N",0,o,"A",0,l,"J",0,r,"K",0,s,"f",0,c,"W",0,h])},33352,t=>{"use strict";var e=t.i(69158),i=t.i(93936),n=t.i(49114),r=t.i(58295);t.i(91577);var a=t.i(92423),s=t.i(6511),l=function(){var t=(0,r.p)(function(t,e,i,n){for(i=i||{},n=t.length;n--;i[t[n]]=e);return i},"o"),e=[6,8,10,11,12,14,16,17,18],i=[1,9],n=[1,10],a=[1,11],s=[1,12],l=[1,13],o=[1,14],c={trace:(0,r.p)(function(){},"trace"),yy:{},symbols_:{error:2,start:3,journey:4,document:5,EOF:6,line:7,SPACE:8,statement:9,NEWLINE:10,title:11,acc_title:12,acc_title_value:13,acc_descr:14,acc_descr_value:15,acc_descr_multiline_value:16,section:17,taskName:18,taskData:19,$accept:0,$end:1},terminals_:{2:"error",4:"journey",6:"EOF",8:"SPACE",10:"NEWLINE",11:"title",12:"acc_title",13:"acc_title_value",14:"acc_descr",15:"acc_descr_value",16:"acc_descr_multiline_value",17:"section",18:"taskName",19:"taskData"},productions_:[0,[3,3],[5,0],[5,2],[7,2],[7,1],[7,1],[7,1],[9,1],[9,2],[9,2],[9,1],[9,1],[9,2]],performAction:(0,r.p)(function(t,e,i,n,r,a,s){var l=a.length-1;switch(r){case 1:return a[l-1];case 2:case 6:case 7:this.$=[];break;case 3:a[l-1].push(a[l]),this.$=a[l-1];break;case 4:case 5:this.$=a[l];break;case 8:n.setDiagramTitle(a[l].substr(6)),this.$=a[l].substr(6);break;case 9:this.$=a[l].trim(),n.setAccTitle(this.$);break;case 10:case 11:this.$=a[l].trim(),n.setAccDescription(this.$);break;case 12:n.addSection(a[l].substr(8)),this.$=a[l].substr(8);break;case 13:n.addTask(a[l-1],a[l]),this.$="task"}},"anonymous"),table:[{3:1,4:[1,2]},{1:[3]},t(e,[2,2],{5:3}),{6:[1,4],7:5,8:[1,6],9:7,10:[1,8],11:i,12:n,14:a,16:s,17:l,18:o},t(e,[2,7],{1:[2,1]}),t(e,[2,3]),{9:15,11:i,12:n,14:a,16:s,17:l,18:o},t(e,[2,5]),t(e,[2,6]),t(e,[2,8]),{13:[1,16]},{15:[1,17]},t(e,[2,11]),t(e,[2,12]),{19:[1,18]},t(e,[2,4]),t(e,[2,9]),t(e,[2,10]),t(e,[2,13])],defaultActions:{},parseError:(0,r.p)(function(t,e){if(e.recoverable)this.trace(t);else{var i=Error(t);throw i.hash=e,i}},"parseError"),parse:(0,r.p)(function(t){var e=this,i=[0],n=[],a=[null],s=[],l=this.table,o="",c=0,h=0,p=0,u=s.slice.call(arguments,1),y=Object.create(this.lexer),d={};for(var f in this.yy)Object.prototype.hasOwnProperty.call(this.yy,f)&&(d[f]=this.yy[f]);y.setInput(t,d),d.lexer=y,d.parser=this,void 0===y.yylloc&&(y.yylloc={});var g=y.yylloc;s.push(g);var x=y.options&&y.options.ranges;function m(){var t;return"number"!=typeof(t=n.pop()||y.lex()||1)&&(t instanceof Array&&(t=(n=t).pop()),t=e.symbols_[t]||t),t}"function"==typeof d.parseError?this.parseError=d.parseError:this.parseError=Object.getPrototypeOf(this).parseError,(0,r.p)(function(t){i.length=i.length-2*t,a.length=a.length-t,s.length=s.length-t},"popStack"),(0,r.p)(m,"lex");for(var k,_,b,v,w,$,T,A,M,S={};;){if(b=i[i.length-1],this.defaultActions[b]?v=this.defaultActions[b]:(null==k&&(k=m()),v=l[b]&&l[b][k]),void 0===v||!v.length||!v[0]){var E="";for($ in M=[],l[b])this.terminals_[$]&&$>2&&M.push("'"+this.terminals_[$]+"'");E=y.showPosition?"Parse error on line "+(c+1)+":\n"+y.showPosition()+"\nExpecting "+M.join(", ")+", got '"+(this.terminals_[k]||k)+"'":"Parse error on line "+(c+1)+": Unexpected "+(1==k?"end of input":"'"+(this.terminals_[k]||k)+"'"),this.parseError(E,{text:y.match,token:this.terminals_[k]||k,line:y.yylineno,loc:g,expected:M})}if(v[0]instanceof Array&&v.length>1)throw Error("Parse Error: multiple actions possible at state: "+b+", token: "+k);switch(v[0]){case 1:i.push(k),a.push(y.yytext),s.push(y.yylloc),i.push(v[1]),k=null,_?(k=_,_=null):(h=y.yyleng,o=y.yytext,c=y.yylineno,g=y.yylloc,p>0&&p--);break;case 2:if(T=this.productions_[v[1]][1],S.$=a[a.length-T],S._$={first_line:s[s.length-(T||1)].first_line,last_line:s[s.length-1].last_line,first_column:s[s.length-(T||1)].first_column,last_column:s[s.length-1].last_column},x&&(S._$.range=[s[s.length-(T||1)].range[0],s[s.length-1].range[1]]),void 0!==(w=this.performAction.apply(S,[o,h,c,d,v[1],a,s].concat(u))))return w;T&&(i=i.slice(0,-1*T*2),a=a.slice(0,-1*T),s=s.slice(0,-1*T)),i.push(this.productions_[v[1]][0]),a.push(S.$),s.push(S._$),A=l[i[i.length-2]][i[i.length-1]],i.push(A);break;case 3:return!0}}return!0},"parse")};function h(){this.yy={}}return c.lexer={EOF:1,parseError:(0,r.p)(function(t,e){if(this.yy.parser)this.yy.parser.parseError(t,e);else throw Error(t)},"parseError"),setInput:(0,r.p)(function(t,e){return this.yy=e||this.yy||{},this._input=t,this._more=this._backtrack=this.done=!1,this.yylineno=this.yyleng=0,this.yytext=this.matched=this.match="",this.conditionStack=["INITIAL"],this.yylloc={first_line:1,first_column:0,last_line:1,last_column:0},this.options.ranges&&(this.yylloc.range=[0,0]),this.offset=0,this},"setInput"),input:(0,r.p)(function(){var t=this._input[0];return this.yytext+=t,this.yyleng++,this.offset++,this.match+=t,this.matched+=t,t.match(/(?:\r\n?|\n).*/g)?(this.yylineno++,this.yylloc.last_line++):this.yylloc.last_column++,this.options.ranges&&this.yylloc.range[1]++,this._input=this._input.slice(1),t},"input"),unput:(0,r.p)(function(t){var e=t.length,i=t.split(/(?:\r\n?|\n)/g);this._input=t+this._input,this.yytext=this.yytext.substr(0,this.yytext.length-e),this.offset-=e;var n=this.match.split(/(?:\r\n?|\n)/g);this.match=this.match.substr(0,this.match.length-1),this.matched=this.matched.substr(0,this.matched.length-1),i.length-1&&(this.yylineno-=i.length-1);var r=this.yylloc.range;return this.yylloc={first_line:this.yylloc.first_line,last_line:this.yylineno+1,first_column:this.yylloc.first_column,last_column:i?(i.length===n.length?this.yylloc.first_column:0)+n[n.length-i.length].length-i[0].length:this.yylloc.first_column-e},this.options.ranges&&(this.yylloc.range=[r[0],r[0]+this.yyleng-e]),this.yyleng=this.yytext.length,this},"unput"),more:(0,r.p)(function(){return this._more=!0,this},"more"),reject:(0,r.p)(function(){return this.options.backtrack_lexer?(this._backtrack=!0,this):this.parseError("Lexical error on line "+(this.yylineno+1)+". You can only invoke reject() in the lexer when the lexer is of the backtracking persuasion (options.backtrack_lexer = true).\n"+this.showPosition(),{text:"",token:null,line:this.yylineno})},"reject"),less:(0,r.p)(function(t){this.unput(this.match.slice(t))},"less"),pastInput:(0,r.p)(function(){var t=this.matched.substr(0,this.matched.length-this.match.length);return(t.length>20?"...":"")+t.substr(-20).replace(/\n/g,"")},"pastInput"),upcomingInput:(0,r.p)(function(){var t=this.match;return t.length<20&&(t+=this._input.substr(0,20-t.length)),(t.substr(0,20)+(t.length>20?"...":"")).replace(/\n/g,"")},"upcomingInput"),showPosition:(0,r.p)(function(){var t=this.pastInput(),e=Array(t.length+1).join("-");return t+this.upcomingInput()+"\n"+e+"^"},"showPosition"),test_match:(0,r.p)(function(t,e){var i,n,r;if(this.options.backtrack_lexer&&(r={yylineno:this.yylineno,yylloc:{first_line:this.yylloc.first_line,last_line:this.last_line,first_column:this.yylloc.first_column,last_column:this.yylloc.last_column},yytext:this.yytext,match:this.match,matches:this.matches,matched:this.matched,yyleng:this.yyleng,offset:this.offset,_more:this._more,_input:this._input,yy:this.yy,conditionStack:this.conditionStack.slice(0),done:this.done},this.options.ranges&&(r.yylloc.range=this.yylloc.range.slice(0))),(n=t[0].match(/(?:\r\n?|\n).*/g))&&(this.yylineno+=n.length),this.yylloc={first_line:this.yylloc.last_line,last_line:this.yylineno+1,first_column:this.yylloc.last_column,last_column:n?n[n.length-1].length-n[n.length-1].match(/\r?\n?/)[0].length:this.yylloc.last_column+t[0].length},this.yytext+=t[0],this.match+=t[0],this.matches=t,this.yyleng=this.yytext.length,this.options.ranges&&(this.yylloc.range=[this.offset,this.offset+=this.yyleng]),this._more=!1,this._backtrack=!1,this._input=this._input.slice(t[0].length),this.matched+=t[0],i=this.performAction.call(this,this.yy,this,e,this.conditionStack[this.conditionStack.length-1]),this.done&&this._input&&(this.done=!1),i)return i;if(this._backtrack)for(var a in r)this[a]=r[a];return!1},"test_match"),next:(0,r.p)(function(){if(this.done)return this.EOF;this._input||(this.done=!0),this._more||(this.yytext="",this.match="");for(var t,e,i,n,r=this._currentRules(),a=0;a<r.length;a++)if((i=this._input.match(this.rules[r[a]]))&&(!e||i[0].length>e[0].length)){if(e=i,n=a,this.options.backtrack_lexer){if(!1!==(t=this.test_match(i,r[a])))return t;if(!this._backtrack)return!1;e=!1;continue}if(!this.options.flex)break}return e?!1!==(t=this.test_match(e,r[n]))&&t:""===this._input?this.EOF:this.parseError("Lexical error on line "+(this.yylineno+1)+". Unrecognized text.\n"+this.showPosition(),{text:"",token:null,line:this.yylineno})},"next"),lex:(0,r.p)(function(){var t=this.next();return t||this.lex()},"lex"),begin:(0,r.p)(function(t){this.conditionStack.push(t)},"begin"),popState:(0,r.p)(function(){return this.conditionStack.length-1>0?this.conditionStack.pop():this.conditionStack[0]},"popState"),_currentRules:(0,r.p)(function(){return this.conditionStack.length&&this.conditionStack[this.conditionStack.length-1]?this.conditions[this.conditionStack[this.conditionStack.length-1]].rules:this.conditions.INITIAL.rules},"_currentRules"),topState:(0,r.p)(function(t){return(t=this.conditionStack.length-1-Math.abs(t||0))>=0?this.conditionStack[t]:"INITIAL"},"topState"),pushState:(0,r.p)(function(t){this.begin(t)},"pushState"),stateStackSize:(0,r.p)(function(){return this.conditionStack.length},"stateStackSize"),options:{"case-insensitive":!0},performAction:(0,r.p)(function(t,e,i,n){switch(i){case 0:case 1:case 3:case 4:break;case 2:return 10;case 5:return 4;case 6:return 11;case 7:return this.begin("acc_title"),12;case 8:return this.popState(),"acc_title_value";case 9:return this.begin("acc_descr"),14;case 10:return this.popState(),"acc_descr_value";case 11:this.begin("acc_descr_multiline");break;case 12:this.popState();break;case 13:return"acc_descr_multiline_value";case 14:return 17;case 15:return 18;case 16:return 19;case 17:return":";case 18:return 6;case 19:return"INVALID"}},"anonymous"),rules:[/^(?:%(?!\{)[^\n]*)/i,/^(?:[^\}]%%[^\n]*)/i,/^(?:[\n]+)/i,/^(?:\s+)/i,/^(?:#[^\n]*)/i,/^(?:journey\b)/i,/^(?:title\s[^#\n;]+)/i,/^(?:accTitle\s*:\s*)/i,/^(?:(?!\n||)*[^\n]*)/i,/^(?:accDescr\s*:\s*)/i,/^(?:(?!\n||)*[^\n]*)/i,/^(?:accDescr\s*\{\s*)/i,/^(?:[\}])/i,/^(?:[^\}]*)/i,/^(?:section\s[^#:\n;]+)/i,/^(?:[^#:\n;]+)/i,/^(?::[^#\n;]+)/i,/^(?::)/i,/^(?:$)/i,/^(?:.)/i],conditions:{acc_descr_multiline:{rules:[12,13],inclusive:!1},acc_descr:{rules:[10],inclusive:!1},acc_title:{rules:[8],inclusive:!1},INITIAL:{rules:[0,1,2,3,4,5,6,7,9,11,14,15,16,17,18,19],inclusive:!0}}},(0,r.p)(h,"Parser"),h.prototype=c,c.Parser=h,new h}();l.parser=l;var o="",c=[],h=[],p=[],u=(0,r.p)(function(){c.length=0,h.length=0,o="",p.length=0,(0,n.M)()},"clear"),y=(0,r.p)(function(t){o=t,c.push(t)},"addSection"),d=(0,r.p)(function(){return c},"getSections"),f=(0,r.p)(function(){let t=k(),e=0;for(;!t&&e<100;)t=k(),e++;return h.push(...p),h},"getTasks"),g=(0,r.p)(function(){let t=[];return h.forEach(e=>{e.people&&t.push(...e.people)}),[...new Set(t)].sort()},"updateActors"),x=(0,r.p)(function(t,e){let i=e.substr(1).split(":"),n=0,r=[];1===i.length?(n=Number(i[0]),r=[]):(n=Number(i[0]),r=i[1].split(","));let a=r.map(t=>t.trim()),s={section:o,type:o,people:a,task:t,score:n};p.push(s)},"addTask"),m=(0,r.p)(function(t){let e={section:o,type:o,description:t,task:t,classes:[]};h.push(e)},"addTaskOrg"),k=(0,r.p)(function(){let t=(0,r.p)(function(t){return p[t].processed},"compileTask"),e=!0;for(let[i,n]of p.entries())t(i),e=e&&n.processed;return e},"compileTasks"),_=(0,r.p)(function(){return g()},"getActors"),b={getConfig:(0,r.p)(()=>(0,n.z)().journey,"getConfig"),clear:u,setDiagramTitle:n.a,getDiagramTitle:n.F,setAccTitle:n.b,getAccTitle:n.d,setAccDescription:n.w,getAccDescription:n.j,addSection:y,getSections:d,getTasks:f,addTask:x,addTaskOrg:m,getActors:_},v=(0,r.p)(t=>`.label {
    font-family: ${t.fontFamily};
    color: ${t.textColor};
  }
  .mouth {
    stroke: #666;
  }

  line {
    stroke: ${t.textColor}
  }

  .legend {
    fill: ${t.textColor};
    font-family: ${t.fontFamily};
  }

  .label text {
    fill: #333;
  }
  .label {
    color: ${t.textColor}
  }

  .face {
    ${t.faceColor?`fill: ${t.faceColor}`:"fill: #FFF8DC"};
    stroke: #999;
  }

  .node rect,
  .node circle,
  .node ellipse,
  .node polygon,
  .node path {
    fill: ${t.mainBkg};
    stroke: ${t.nodeBorder};
    stroke-width: 1px;
  }

  .node .label {
    text-align: center;
  }
  .node.clickable {
    cursor: pointer;
  }

  .arrowheadPath {
    fill: ${t.arrowheadColor};
  }

  .edgePath .path {
    stroke: ${t.lineColor};
    stroke-width: 1.5px;
  }

  .flowchart-link {
    stroke: ${t.lineColor};
    fill: none;
  }

  .edgeLabel {
    background-color: ${t.edgeLabelBackground};
    rect {
      opacity: 0.5;
    }
    text-align: center;
  }

  .cluster rect {
  }

  .cluster text {
    fill: ${t.titleColor};
  }

  div.mermaidTooltip {
    position: absolute;
    text-align: center;
    max-width: 200px;
    padding: 2px;
    font-family: ${t.fontFamily};
    font-size: 12px;
    background: ${t.tertiaryColor};
    border: 1px solid ${t.border2};
    border-radius: 2px;
    pointer-events: none;
    z-index: 100;
  }

  .task-type-0, .section-type-0  {
    ${t.fillType0?`fill: ${t.fillType0}`:""};
  }
  .task-type-1, .section-type-1  {
    ${t.fillType0?`fill: ${t.fillType1}`:""};
  }
  .task-type-2, .section-type-2  {
    ${t.fillType0?`fill: ${t.fillType2}`:""};
  }
  .task-type-3, .section-type-3  {
    ${t.fillType0?`fill: ${t.fillType3}`:""};
  }
  .task-type-4, .section-type-4  {
    ${t.fillType0?`fill: ${t.fillType4}`:""};
  }
  .task-type-5, .section-type-5  {
    ${t.fillType0?`fill: ${t.fillType5}`:""};
  }
  .task-type-6, .section-type-6  {
    ${t.fillType0?`fill: ${t.fillType6}`:""};
  }
  .task-type-7, .section-type-7  {
    ${t.fillType0?`fill: ${t.fillType7}`:""};
  }

  .actor-0 {
    ${t.actor0?`fill: ${t.actor0}`:""};
  }
  .actor-1 {
    ${t.actor1?`fill: ${t.actor1}`:""};
  }
  .actor-2 {
    ${t.actor2?`fill: ${t.actor2}`:""};
  }
  .actor-3 {
    ${t.actor3?`fill: ${t.actor3}`:""};
  }
  .actor-4 {
    ${t.actor4?`fill: ${t.actor4}`:""};
  }
  .actor-5 {
    ${t.actor5?`fill: ${t.actor5}`:""};
  }
  ${(0,i.f)()}
`,"getStyles"),w=(0,r.p)(function(t,i){return(0,e.J)(t,i)},"drawRect"),$=(0,r.p)(function(t,e){let i=t.append("circle").attr("cx",e.cx).attr("cy",e.cy).attr("class","face").attr("r",15).attr("stroke-width",2).attr("overflow","visible"),n=t.append("g");function a(t){let i=(0,s.f)().startAngle(Math.PI/2).endAngle(Math.PI/2*3).innerRadius(7.5).outerRadius(15/2.2);t.append("path").attr("class","mouth").attr("d",i).attr("transform","translate("+e.cx+","+(e.cy+2)+")")}function l(t){let i=(0,s.f)().startAngle(3*Math.PI/2).endAngle(Math.PI/2*5).innerRadius(7.5).outerRadius(15/2.2);t.append("path").attr("class","mouth").attr("d",i).attr("transform","translate("+e.cx+","+(e.cy+7)+")")}function o(t){t.append("line").attr("class","mouth").attr("stroke",2).attr("x1",e.cx-5).attr("y1",e.cy+7).attr("x2",e.cx+5).attr("y2",e.cy+7).attr("class","mouth").attr("stroke-width","1px").attr("stroke","#666")}return n.append("circle").attr("cx",e.cx-5).attr("cy",e.cy-5).attr("r",1.5).attr("stroke-width",2).attr("fill","#666").attr("stroke","#666"),n.append("circle").attr("cx",e.cx+5).attr("cy",e.cy-5).attr("r",1.5).attr("stroke-width",2).attr("fill","#666").attr("stroke","#666"),(0,r.p)(a,"smile"),(0,r.p)(l,"sad"),(0,r.p)(o,"ambivalent"),e.score>3?a(n):e.score<3?l(n):o(n),i},"drawFace"),T=(0,r.p)(function(t,e){let i=t.append("circle");return i.attr("cx",e.cx),i.attr("cy",e.cy),i.attr("class","actor-"+e.pos),i.attr("fill",e.fill),i.attr("stroke",e.stroke),i.attr("r",e.r),void 0!==i.class&&i.attr("class",i.class),void 0!==e.title&&i.append("title").text(e.title),i},"drawCircle"),A=(0,r.p)(function(t,i){return(0,e.K)(t,i)},"drawText"),M=(0,r.p)(function(t,i,n){let r=t.append("g"),a=(0,e.f)();a.x=i.x,a.y=i.y,a.fill=i.fill,a.width=n.width*i.taskCount+n.diagramMarginX*(i.taskCount-1),a.height=n.height,a.class="journey-section section-type-"+i.num,a.rx=3,a.ry=3,w(r,a),C(n)(i.text,r,a.x,a.y,a.width,a.height,{class:"journey-section section-type-"+i.num},n,i.colour)},"drawSection"),S=-1,E=(0,r.p)(function(t,i,n){let r=i.x+n.width/2,a=t.append("g");S++,a.append("line").attr("id","task"+S).attr("x1",r).attr("y1",i.y).attr("x2",r).attr("y2",450).attr("class","task-line").attr("stroke-width","1px").attr("stroke-dasharray","4 2").attr("stroke","#666"),$(a,{cx:r,cy:300+(5-i.score)*30,score:i.score});let s=(0,e.f)();s.x=i.x,s.y=i.y,s.fill=i.fill,s.width=n.width,s.height=n.height,s.class="task task-type-"+i.num,s.rx=3,s.ry=3,w(a,s);let l=i.x+14;i.people.forEach(t=>{let e=i.actors[t].color;T(a,{cx:l,cy:i.y,r:7,fill:e,stroke:"#000",title:t,pos:i.actors[t].position}),l+=10}),C(n)(i.task,a,s.x,s.y,s.width,s.height,{class:"task"},n,i.colour)},"drawTask"),C=function(){function t(t,e,i,r,a,s,l,o){n(e.append("text").attr("x",i+a/2).attr("y",r+s/2+5).style("font-color",o).style("text-anchor","middle").text(t),l)}function e(t,e,i,r,a,s,l,o,c){let{taskFontSize:h,taskFontFamily:p}=o,u=t.split(/<br\s*\/?>/gi);for(let t=0;t<u.length;t++){let o=t*h-h*(u.length-1)/2,y=e.append("text").attr("x",i+a/2).attr("y",r).attr("fill",c).style("text-anchor","middle").style("font-size",h).style("font-family",p);y.append("tspan").attr("x",i+a/2).attr("dy",o).text(u[t]),y.attr("y",r+s/2).attr("dominant-baseline","central").attr("alignment-baseline","central"),n(y,l)}}function i(t,i,r,a,s,l,o,c){let h=i.append("switch"),p=h.append("foreignObject").attr("x",r).attr("y",a).attr("width",s).attr("height",l).attr("position","fixed").append("xhtml:div").style("display","table").style("height","100%").style("width","100%");p.append("div").attr("class","label").style("display","table-cell").style("text-align","center").style("vertical-align","middle").text(t),e(t,h,r,a,s,l,o,c),n(p,o)}function n(t,e){for(let i in e)i in e&&t.attr(i,e[i])}return(0,r.p)(t,"byText"),(0,r.p)(e,"byTspan"),(0,r.p)(i,"byFo"),(0,r.p)(n,"_setTextAttrs"),function(n){return"fo"===n.textPlacement?i:"old"===n.textPlacement?t:e}}(),I=(0,r.p)(function(t){t.append("defs").append("marker").attr("id","arrowhead").attr("refX",5).attr("refY",2).attr("markerWidth",6).attr("markerHeight",4).attr("orient","auto").append("path").attr("d","M 0,0 V 4 L6,2 Z")},"initGraphics"),P=(0,r.p)(function(t){Object.keys(t).forEach(function(e){F[e]=t[e]})},"setConf"),j={},O=0;function R(t){let e=(0,n.z)().journey,i=e.maxLabelWidth;O=0;let r=60;Object.keys(j).forEach(n=>{let a=j[n].color;T(t,{cx:20,cy:r,r:7,fill:a,stroke:"#000",pos:j[n].position});let s=t.append("text").attr("visibility","hidden").text(n),l=s.node().getBoundingClientRect().width;s.remove();let o=[];if(l<=i)o=[n];else{let e=n.split(" "),r="";s=t.append("text").attr("visibility","hidden"),e.forEach(t=>{let e=r?`${r} ${t}`:t;if(s.text(e),s.node().getBoundingClientRect().width>i){if(r&&o.push(r),r=t,s.text(t),s.node().getBoundingClientRect().width>i){let e="";for(let n of t)e+=n,s.text(e+"-"),s.node().getBoundingClientRect().width>i&&(o.push(e.slice(0,-1)+"-"),e=n);r=e}}else r=e}),r&&o.push(r),s.remove()}o.forEach((i,n)=>{let a=A(t,{x:40,y:r+7+20*n,fill:"#666",text:i,textMargin:e.boxTextMargin??5}).node().getBoundingClientRect().width;a>O&&a>e.leftMargin-a&&(O=a)}),r+=Math.max(20,20*o.length)})}(0,r.p)(R,"drawActorLegend");var F=(0,n.z)().journey,N=0,V=(0,r.p)(function(t,e,i,r){let s,l=(0,n.z)(),o=l.journey.titleColor,c=l.journey.titleFontSize,h=l.journey.titleFontFamily,p=l.securityLevel;"sandbox"===p&&(s=(0,a.f)("#i"+e));let u="sandbox"===p?(0,a.f)(s.nodes()[0].contentDocument.body):(0,a.f)("body");B.init();let y=u.select("#"+e);I(y);let d=r.db.getTasks(),f=r.db.getDiagramTitle(),g=r.db.getActors();for(let t in j)delete j[t];let x=0;g.forEach(t=>{j[t]={color:F.actorColours[x%F.actorColours.length],position:x},x++}),R(y),N=F.leftMargin+O,B.insert(0,0,N,50*Object.keys(j).length),L(y,d,0);let m=B.getBounds();f&&y.append("text").text(f).attr("x",N).attr("font-size",c).attr("font-weight","bold").attr("y",25).attr("fill",o).attr("font-family",h);let k=m.stopy-m.starty+2*F.diagramMarginY,_=N+m.stopx+2*F.diagramMarginX;(0,n.m)(y,k,_,F.useMaxWidth),y.append("line").attr("x1",N).attr("y1",4*F.height).attr("x2",_-N-4).attr("y2",4*F.height).attr("stroke-width",4).attr("stroke","black").attr("marker-end","url(#arrowhead)");let b=70*!!f;y.attr("viewBox",`${m.startx} -25 ${_} ${k+b}`),y.attr("preserveAspectRatio","xMinYMin meet"),y.attr("height",k+b+25)},"draw"),B={data:{startx:void 0,stopx:void 0,starty:void 0,stopy:void 0},verticalPos:0,sequenceItems:[],init:(0,r.p)(function(){this.sequenceItems=[],this.data={startx:void 0,stopx:void 0,starty:void 0,stopy:void 0},this.verticalPos=0},"init"),updateVal:(0,r.p)(function(t,e,i,n){void 0===t[e]?t[e]=i:t[e]=n(i,t[e])},"updateVal"),updateBounds:(0,r.p)(function(t,e,i,a){let s=(0,n.z)().journey,l=this,o=0;function c(n){return(0,r.p)(function(r){o++;let c=l.sequenceItems.length-o+1;l.updateVal(r,"starty",e-c*s.boxMargin,Math.min),l.updateVal(r,"stopy",a+c*s.boxMargin,Math.max),l.updateVal(B.data,"startx",t-c*s.boxMargin,Math.min),l.updateVal(B.data,"stopx",i+c*s.boxMargin,Math.max),"activation"!==n&&(l.updateVal(r,"startx",t-c*s.boxMargin,Math.min),l.updateVal(r,"stopx",i+c*s.boxMargin,Math.max),l.updateVal(B.data,"starty",e-c*s.boxMargin,Math.min),l.updateVal(B.data,"stopy",a+c*s.boxMargin,Math.max))},"updateItemBounds")}(0,r.p)(c,"updateFn"),this.sequenceItems.forEach(c())},"updateBounds"),insert:(0,r.p)(function(t,e,i,n){let r=Math.min(t,i),a=Math.max(t,i),s=Math.min(e,n),l=Math.max(e,n);this.updateVal(B.data,"startx",r,Math.min),this.updateVal(B.data,"starty",s,Math.min),this.updateVal(B.data,"stopx",a,Math.max),this.updateVal(B.data,"stopy",l,Math.max),this.updateBounds(r,s,a,l)},"insert"),bumpVerticalPos:(0,r.p)(function(t){this.verticalPos=this.verticalPos+t,this.data.stopy=this.verticalPos},"bumpVerticalPos"),getVerticalPos:(0,r.p)(function(){return this.verticalPos},"getVerticalPos"),getBounds:(0,r.p)(function(){return this.data},"getBounds")},z=F.sectionFills,D=F.sectionColours,L=(0,r.p)(function(t,e,i){let r=(0,n.z)().journey,a="",s=i+(2*r.height+r.diagramMarginY),l=0,o="#CCC",c="black",h=0;for(let[i,n]of e.entries()){if(a!==n.section){o=z[l%z.length],h=l%z.length,c=D[l%D.length];let s=0,p=n.section;for(let t=i;t<e.length;t++)if(e[t].section==p)s+=1;else break;M(t,{x:i*r.taskMargin+i*r.width+N,y:50,text:n.section,fill:o,num:h,colour:c,taskCount:s},r),a=n.section,l++}let p=n.people.reduce((t,e)=>(j[e]&&(t[e]=j[e]),t),{});n.x=i*r.taskMargin+i*r.width+N,n.y=s,n.width=r.diagramMarginX,n.height=r.diagramMarginY,n.colour=c,n.fill=o,n.num=h,n.actors=p,E(t,n,r),B.insert(n.x,n.y,n.x+n.width+r.taskMargin,450)}},"drawTasks"),Y={setConf:P,draw:V},U={parser:l,db:b,renderer:Y,styles:v,init:(0,r.p)(t=>{Y.setConf(t.journey),b.clear()},"init")};t.s(["diagram",0,U])}]);