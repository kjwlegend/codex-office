/* Real geometry, not a sprite skin. One employee per observed Agent.
   Shared meshes/materials; render-on-demand when there is no observed activity. */
(() => {
  'use strict';
  const i18n=window.CodexI18n, ui=i18n.ui;
  const T=window.CodexThree;if(!T)return;
  const $=id=>document.getElementById(id);
  const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const hash=v=>{let h=2166136261;for(const c of String(v)){h^=c.charCodeAt(0);h=Math.imul(h,16777619);}return h>>>0;};
  const coworkerSpecies=['human','cow','horse'];
  const overviewPolicy={enterCount:32,exitCount:24,simplifyBelow:40,detailAbove:60};
  const statusColors={working:0x4f46e5,waiting_agents:0xd97706,waiting_user:0xf59e0b,idle:0x64748b,unknown:0x94a3b8,failed:0xef4444,interrupted:0x8b5cf6,archived:0x94a3b8};
  const toolVisuals={
    codex:{hex:'#10a37f',color:0x10a37f,shirt:0x1c6b5a,accent:0x34d399,screenBg:'#0b211f',screenInk:'#34d399',screenDim:'#1a4d43',short:'CODEX'},
    claude_code:{hex:'#d97757',color:0xd97757,shirt:0x964c37,accent:0xfb923c,screenBg:'#261712',screenInk:'#fb923c',screenDim:'#5c3425',short:'CLAUDE'},
    gemini_cli:{hex:'#3b82f6',color:0x3b82f6,shirt:0x2c5694,accent:0x60a5fa,screenBg:'#101c38',screenInk:'#60a5fa',screenDim:'#274173',short:'GEMINI'},
    antigravity:{hex:'#6366f1',color:0x6366f1,shirt:0x433899,accent:0x818cf8,screenBg:'#151336',screenInk:'#a5b4fc',screenDim:'#3730a3',short:'AGY'},
    cursor:{hex:'#0ea5e9',color:0x0ea5e9,shirt:0x185c82,accent:0x38bdf8,screenBg:'#0c2133',screenInk:'#38bdf8',screenDim:'#1e496b',short:'CURSOR'},
    opencode:{hex:'#f59e0b',color:0xf59e0b,shirt:0x8a5e1e,accent:0xfbbf24,screenBg:'#261c0c',screenInk:'#fbbf24',screenDim:'#5c4218',short:'OPEN'},
    oh_my_pi:{hex:'#ec4899',color:0xec4899,shirt:0x9d174d,accent:0xf472b6,screenBg:'#2a1020',screenInk:'#f472b6',screenDim:'#6b1d45',short:'OMP'},
    pi:{hex:'#8b5cf6',color:0x8b5cf6,shirt:0x5b21b6,accent:0xa78bfa,screenBg:'#1c1238',screenInk:'#a78bfa',screenDim:'#4c1d95',short:'PI'},
    deepseek_harness:{hex:'#2563eb',color:0x2563eb,shirt:0x1e40af,accent:0x60a5fa,screenBg:'#0d1c3d',screenInk:'#60a5fa',screenDim:'#1e3a8a',short:'DSH'},
    grok:{hex:'#334155',color:0x334155,shirt:0x1e293b,accent:0x94a3b8,screenBg:'#0f172a',screenInk:'#cbd5e1',screenDim:'#334155',short:'GROK'},
    zcode:{hex:'#14b8a6',color:0x14b8a6,shirt:0x115e59,accent:0x2dd4bf,screenBg:'#0a2422',screenInk:'#2dd4bf',screenDim:'#134e4a',short:'ZCODE'},
    minimax_code:{hex:'#f43f5e',color:0xf43f5e,shirt:0xbe123c,accent:0xfb7185,screenBg:'#2d0b16',screenInk:'#fb7185',screenDim:'#7f1d1d',short:'MINIMAX'},
  };
  const toolVisual=n=>toolVisuals[n?.agent_tool||'codex']||toolVisuals.codex;
  const shirts=[0x4f46e5,0x0ea5e9,0x10a37f,0xd97757,0x8b5cf6,0x334155],skins=[0xe8b590,0xc88d65,0xf2cab0,0xa97050,0xddaf92],hairs=[0x2a2321,0x523c31,0x1e252e,0x7d6b61,0x382d2d];
  const teamPalette=[0x4f46e5,0x0ea5e9,0x10b981,0xf59e0b,0x8b5cf6,0xec4899];
  const defaultTeamColor=id=>teamPalette[hash(id)%teamPalette.length];
  const personal=window.CodexOfficePreferences;
  const hex=color=>'#'+color.toString(16).padStart(6,'0');
  const brief=(value,length=40)=>{const chars=Array.from(String(value??'').replace(/\s+/g,' ').trim());return chars.length>length?chars.slice(0,length).join('')+'…':chars.join('');};
  const parent=n=>n.kind==='subagent'?n.parent_agent_id:n.business_parent_id;
  function create(viewport,onSelect){
    const teamProjects=new Map();
    const teamColor=id=>{const c=personal.project(teamProjects.get(id));return c==='auto'?defaultTeamColor(id):parseInt(c.slice(1),16);};
    const host=$('agent-3d'),labels=$('agent-3d-labels'),tooltip=$('agent-3d-tooltip');let renderer;
    try{renderer=new T.WebGLRenderer({antialias:true,powerPreference:'high-performance'});}
    catch(_){host.dataset.ready='unavailable';$('agent-3d-error').hidden=false;return {available:false,setVisible(){},dispose(){},debug:()=>({available:false})};}
    renderer.setPixelRatio(Math.min(devicePixelRatio||1,2));renderer.outputColorSpace=T.SRGBColorSpace;
    renderer.toneMapping=T.ACESFilmicToneMapping;renderer.toneMappingExposure=1.06;
    renderer.shadowMap.enabled=true;renderer.shadowMap.type=T.PCFShadowMap;renderer.shadowMap.autoUpdate=false;
    renderer.domElement.className='agent-three-canvas';renderer.domElement.setAttribute('aria-label',ui('可旋转的三维 Agent 办公空间'));host.prepend(renderer.domElement);
    const scene=new T.Scene();scene.background=new T.Color(0xeef2f9);
    const camera=new T.PerspectiveCamera(37,1,.1,3000),controls=new T.OrbitControls(camera,renderer.domElement);
    controls.enableDamping=true;controls.dampingFactor=.095;controls.maxPolarAngle=Math.PI*.46;controls.minPolarAngle=.15;
    controls.minDistance=4;controls.maxDistance=3000;controls.screenSpacePanning=false;
    controls.mouseButtons={LEFT:T.MOUSE.ROTATE,MIDDLE:T.MOUSE.DOLLY,RIGHT:T.MOUSE.PAN};
    controls.touches={ONE:T.TOUCH.ROTATE,TWO:T.TOUCH.DOLLY_PAN};
    const ambient=new T.HemisphereLight(0xf8faff,0xcbd5e1,1.15);scene.add(ambient);
    const sun=new T.DirectionalLight(0xfdfbff,2.65);sun.castShadow=true;sun.shadow.mapSize.set(2048,2048);sun.shadow.bias=-.0005;sun.shadow.normalBias=.024;scene.add(sun,sun.target);
    const fill=new T.DirectionalLight(0xdbeafe,.85);fill.position.set(12,10,-8);scene.add(fill);
    // One shared portrait fill reveals facial planes in dark close-ups without
    // adding a point light for every employee or brightening the cell background.
    const portraitFill=new T.DirectionalLight(0xdbeafe,0);scene.add(portraitFill,portraitFill.target);
    const studio=new T.RoomEnvironment(),pmrem=new T.PMREMGenerator(renderer),environment=pmrem.fromScene(studio,.04);
    scene.environment=environment.texture;scene.environmentIntensity=.42;studio.dispose();pmrem.dispose();
    const renderTarget=new T.WebGLRenderTarget(1,1,{type:T.HalfFloatType,samples:4});
    const composer=new T.EffectComposer(renderer,renderTarget),renderPass=new T.RenderPass(scene,camera);
    const ao=new T.GTAOPass(scene,camera,1,1),outputPass=new T.OutputPass();
    ao.updateGtaoMaterial({radius:.28,thickness:.3,distanceExponent:1.5,samples:8});ao.blendIntensity=.65;
    // Transparent windows, relationship paths and activity glows must not cast
    // solid phantom silhouettes into the contact-shadow buffer.
    const originalVisibility=ao._overrideVisibility.bind(ao);
    ao._overrideVisibility=()=>{originalVisibility();scene.traverse(o=>{if(o.visible&&(o.userData.nonInteractive||o.material?.transparent)){ao._visibilityCache.push(o);o.visible=false;}});};
    composer.addPass(renderPass);composer.addPass(ao);composer.addPass(outputPass);
    renderer.info.autoReset=false;
    const architecture=new T.Group(),people=new T.Group(),links=new T.Group(),overviewPeople=new T.Group();scene.add(architecture,people,links,overviewPeople);
    const mats=new Map(),geos=new Map(),textures=new Map(),actors=new Map(),raycaster=new T.Raycaster(),pointer=new T.Vector2(),reduced=matchMedia('(prefers-reduced-motion: reduce)');
    let rooms=[],walls=[],edgeObjects=[],projectLabels=[],mode='office',officeTheme='day',topology='',selected='',hovered='',visible=false,lost=false,motion=false,observation='offline',raf=0,dirty=true,lastFrame=0,fitDistance=1,pointerStart=null;
    let localLightCount=0,localeStamp=i18n.locale,cameraPreset='iso',userNavigated=false,leaderMarkup='',lastUpdateData=null;
    let overviewParts=[],overviewActors=[],overviewCount=0,culledCount=0,renderedFrames=0,architectureBatches=[],crowdedView=false,inViewCount=0;
    let glide=null,dampingActive=false;
    const prevCamPos=new T.Vector3(),prevCamTarget=new T.Vector3();
    try{const saved=localStorage.getItem('codex-office-3d-theme');if(['day','night'].includes(saved))officeTheme=saved;}catch(_){}
    const isDarkTheme=()=>mode==='prison'||(mode==='office'&&officeTheme==='night');
    const frustum=new T.Frustum(),viewMatrix=new T.Matrix4(),actorSphere=new T.Sphere(),projectedCorner=new T.Vector3(),instanceTransform=new T.Object3D(),instanceColor=new T.Color();
    const viewHistory=[];
    function committedCamera(){return glide?{pos:glide.toPos,target:glide.toTarget}:{pos:camera.position,target:controls.target};}
    function stopMotion(){glide=null;dampingActive=false;}
    function snapControls(){stopMotion();const prev=controls.enableDamping;controls.enableDamping=false;controls.update();controls.enableDamping=prev;}
    function flyTo(toPos,toTarget,duration=320){
      if(reduced.matches||duration<=0){camera.position.copy(toPos);controls.target.copy(toTarget);snapControls();invalidate();return;}
      dampingActive=false;
      glide={fromPos:camera.position.clone(),fromTarget:controls.target.clone(),toPos:toPos.clone(),toTarget:toTarget.clone(),start:performance.now(),duration};
      invalidate();
    }
    function rememberView(){
      const cur=committedCamera();
      const view={camera:cur.pos.toArray(),target:cur.target.toArray(),preset:cameraPreset,distance:fitDistance},last=viewHistory.at(-1);
      if(!last||JSON.stringify(last)!==JSON.stringify(view)){viewHistory.push(view);if(viewHistory.length>12)viewHistory.shift();}
      $('agent-view-back').disabled=!viewHistory.length;
    }
    function previousView(){const view=viewHistory.pop();if(!view)return;userNavigated=true;cameraPreset=view.preset;$('agent-camera').value=cameraPreset;fitDistance=view.distance;camera.position.fromArray(view.camera);controls.target.fromArray(view.target);snapControls();$('agent-view-back').disabled=!viewHistory.length;invalidate();}
    $('agent-view-back').addEventListener('click',previousView);
    function applyOfficeTheme(next){
      if(!['day','night'].includes(next)||next===officeTheme)return;
      officeTheme=next;try{localStorage.setItem('codex-office-3d-theme',officeTheme);}catch(_){}
      syncThemeControls();
      if(mode==='office'&&lastUpdateData){topology='';update({...lastUpdateData,fit:false});}
    }
    function syncThemeControls(){
      const isNight=mode==='office'&&officeTheme==='night';
      host.dataset.officeTheme=officeTheme;
      viewport.dataset.officeTheme=mode==='office'?officeTheme:'';
      if($('agent-office-theme'))$('agent-office-theme').value=officeTheme;
      const sw=$('agent-3d-mood-switch');
      if(sw){
        sw.hidden=mode!=='office';
        for(const b of sw.querySelectorAll('[data-office-theme]'))b.setAttribute('aria-pressed',String(b.dataset.officeTheme===officeTheme));
      }
      if($('agent-office-theme')?.closest('label'))$('agent-office-theme').closest('label').hidden=mode!=='office';
      if(isNight)host.dataset.dark='true';else host.dataset.dark=mode==='prison'?'true':'false';
    }
    $('agent-office-theme')?.addEventListener('change',e=>applyOfficeTheme(e.target.value));
    $('agent-3d-mood-switch')?.addEventListener('click',e=>{const btn=e.target.closest('[data-office-theme]');if(btn)applyOfficeTheme(btn.dataset.officeTheme);});
    viewport.addEventListener('keydown',e=>{
      if(e.target!==viewport||!visible||e.ctrlKey||e.metaKey||e.altKey)return;
      const key=e.key.toLowerCase();
      if(key==='b'){e.preventDefault();previousView();}
      if(key==='v'){e.preventDefault();const values=['iso','top','desk'];setCameraPreset(values[(values.indexOf(cameraPreset)+1)%values.length]);$('agent-camera').value=cameraPreset;}
      if(key==='n'){e.preventDefault();$('agent-roster').open=true;$('agent-roster-search').focus();}
      if(key==='/'){e.preventDefault();$('agent-search').focus();}
    });
    let labelMode='auto';try{const saved=localStorage.getItem('codex-office-labels');if(['auto','quiet','detailed'].includes(saved))labelMode=saved;}catch(_){}
    $('agent-label-mode').value=labelMode;
    $('agent-label-mode').addEventListener('change',e=>{labelMode=e.target.value;try{localStorage.setItem('codex-office-labels',labelMode);}catch(_){}invalidate();});
    let linkMode='active';try{const saved=localStorage.getItem('codex-office-links');if(['all','active','inspect'].includes(saved))linkMode=saved;}catch(_){}
    $('agent-link-mode').value=linkMode;
    $('agent-link-mode').addEventListener('change',e=>{linkMode=e.target.value;try{localStorage.setItem('codex-office-links',linkMode);}catch(_){}emphasize();});
    let rosterKey='',rosterQuery='',rosterScope='all',rosterTool='',rosterPinned=false;
    $('agent-roster-search').addEventListener('input',e=>{rosterQuery=e.target.value.trim().toLocaleLowerCase();updateRoster();});
    $('agent-roster-pin')?.addEventListener('click',()=>{
      rosterPinned=!rosterPinned;
      $('agent-roster-pin').setAttribute('aria-pressed',String(rosterPinned));
      $('agent-roster-pin').title=rosterPinned?ui('取消固定'):ui('保持展开');
    });
    function updateToolStrip(){
      const strip=$('agent-3d-tool-strip');if(!strip)return;
      const scopeTool=$('agent-tool')?.value||'';
      const counts=new Map();
      const allNodes=lastUpdateData?.allNodes||[...actors.values()].map(a=>a.node);
      for(const n of allNodes){const t=n.agent_tool||'codex';counts.set(t,(counts.get(t)||0)+1);}
      if(counts.size<=1&&!scopeTool){strip.hidden=true;strip.innerHTML='';return;}
      strip.hidden=false;
      const items=[['',ui('全部工具'),allNodes.length,'#4f46e5'],...[...counts.entries()].sort((a,b)=>b[1]-a[1]).map(([id,c])=>{const info=window.CodexWorkspace?.toolInfo?.(id)||{short:id,color:'#4f46e5'};return [id,info.short,c,info.color];})];
      strip.innerHTML=items.map(([id,label,c,color])=>'<button type="button" data-quick-tool="'+esc(id)+'" aria-pressed="'+String(scopeTool===id)+'" style="--tool-color:'+color+'"><i></i><span>'+esc(label)+'</span><b>'+c+'</b></button>').join('');
    }
    $('agent-3d-tool-strip')?.addEventListener('click',e=>{
      const btn=e.target.closest('[data-quick-tool]');if(!btn)return;
      const sel=$('agent-tool');if(!sel)return;
      sel.value=btn.dataset.quickTool;sel.dispatchEvent(new Event('change',{bubbles:true}));
    });
    function updateRoster(){
      const toolCounts=new Map();for(const a of actors.values()){const t=a.node.agent_tool||'codex';toolCounts.set(t,(toolCounts.get(t)||0)+1);}
      if(rosterTool&&!toolCounts.has(rosterTool))rosterTool='';
      const key=JSON.stringify([i18n.locale,observation,selected,rosterQuery,rosterScope,rosterTool,rooms.map(r=>[r.id,r.name]),[...actors.values()].map(a=>[a.id,a.node.title,personal.name(a.node),a.node.status,a.node.status_label,a.node.agent_name,a.node.agent_tool,a.node.project_id,a.node.task_summary])]);
      if(key===rosterKey)return;rosterKey=key;
      const pills=$('agent-roster-tool-pills');
      if(pills){
        if(toolCounts.size>1){
          pills.hidden=false;
          pills.innerHTML='<button type="button" data-roster-tool="" aria-pressed="'+String(!rosterTool)+'">'+esc(ui('所有工具'))+'</button>'+[...toolCounts.entries()].sort((a,b)=>b[1]-a[1]).map(([id,c])=>{
            const info=window.CodexWorkspace?.toolInfo?.(id)||{short:id,color:'#4f46e5'};
            return '<button type="button" data-roster-tool="'+esc(id)+'" aria-pressed="'+String(rosterTool===id)+'" style="--tool-color:'+info.color+'"><i></i>'+esc(info.short)+' '+c+'</button>';
          }).join('');
        }else{pills.hidden=true;pills.innerHTML='';}
      }
      const panel=$('agent-roster-list'),focused=document.activeElement?.dataset.rosterAgent,scroll=$('agent-roster-panel').scrollTop;
      const matches=a=>(!rosterTool||(a.node.agent_tool||'codex')===rosterTool)&&(rosterScope==='all'||observation==='live'&&(rosterScope==='working'?a.activityLive:['waiting_user','unknown','failed','interrupted'].includes(a.node.status)))&&[a.node.project,a.node.title,a.node.agent_name,personal.name(a.node),a.node.task_summary,(window.CodexWorkspace?.toolInfo?.(a.node.agent_tool||'codex')?.label||'')].join(' ').toLocaleLowerCase().includes(rosterQuery);
      const matched=[...actors.values()].filter(matches).length;
      $('agent-roster-count').textContent=String(rooms.length);
      for(const b of $('agent-roster-panel').querySelectorAll('[data-roster-scope]'))b.setAttribute('aria-pressed',String(b.dataset.rosterScope===rosterScope));
      panel.innerHTML='<p class="agent-roster-note">'+esc(observation==='live'?ui('可见员工')+' · '+matched+' / '+actors.size:observation==='paused'?ui('观察已暂停，显示最后记录'):ui('当前状态待确认'))+'</p>'+rooms.map(r=>{
        const members=r.nodes.map(n=>actors.get(n.id)).filter(a=>a&&matches(a)),working=members.filter(a=>a.activityLive).length;if(!members.length)return '';
        return '<section><button class="agent-roster-project" data-roster-project="'+esc(r.id)+'" aria-label="'+esc(ui('定位办公区：')+r.name)+'"><strong>'+esc(r.name)+'</strong><span>'+members.length+' · '+esc(ui('可见员工'))+(observation==='live'?' / '+working+' '+esc(ui('执行中')):'')+'</span></button><div class="agent-roster-members">'+members.map(a=>{
          const n=a.node,name=personal.get(n.id).nickname||(n.kind==='subagent'?n.agent_name:n.title),status=observation==='live'?i18n.systemText(n.status_label):ui('最后记录'),color=observation==='live'?statusColors[n.status]||statusColors.unknown:statusColors.unknown;
          const tinfo=window.CodexWorkspace?.toolInfo?.(n.agent_tool||'codex')||{short:'Codex',color:'#10a37f'};
          return '<button data-roster-agent="'+esc(a.id)+'" aria-current="'+String(a.id===selected)+'" aria-label="'+esc(ui('检查员工：')+name)+'" title="'+esc(n.task_summary||n.title)+'"><i style="background:'+hex(color)+'"></i><span><b class="agent-tool-chip" style="--tool-color:'+tinfo.color+'">'+esc(tinfo.short)+'</b> <b>'+esc(n.kind==='subagent'?'Subagent':ui('主 Agent'))+'</b> '+esc(brief(name,28))+'<em>'+esc(brief(n.task_summary||n.title,64))+'</em></span><small>'+esc(status)+'</small></button>';
        }).join('')+'</div></section>';
      }).join('')+(matched?'':'<div class="agent-roster-empty"><p>'+esc(ui('没有匹配的员工'))+'</p><small>'+esc(ui('仅筛选导航列表，不改变画布'))+'</small><button data-roster-clear>'+esc(ui('清除导航筛选'))+'</button></div>');
      $('agent-roster-panel').scrollTop=scroll;
      if(focused)for(const button of panel.querySelectorAll('[data-roster-agent]'))if(button.dataset.rosterAgent===focused)button.focus({preventScroll:true});
    }
    $('agent-roster-panel').addEventListener('click',e=>{
      const scope=e.target.closest('[data-roster-scope]');if(scope){rosterScope=scope.dataset.rosterScope;updateRoster();return;}
      const rtool=e.target.closest('[data-roster-tool]');if(rtool){rosterTool=rtool.dataset.rosterTool;updateRoster();return;}
      if(e.target.closest('[data-roster-clear]')){rosterScope='all';rosterTool='';rosterQuery='';$('agent-roster-search').value='';updateRoster();$('agent-roster-search').focus();return;}
      const project=e.target.closest('[data-roster-project]'),employee=e.target.closest('[data-roster-agent]');
      if(project){focusProject(project.dataset.rosterProject);if(!rosterPinned){$('agent-roster').open=false;$('agent-roster').querySelector('summary').focus();}}
      if(employee){if(!rosterPinned)$('agent-roster').open=false;onSelect(employee.dataset.rosterAgent);$('agent-close-detail')?.focus();}
    });
    for(const id of ['agent-roster','agent-display-controls'])$(id).addEventListener('toggle',()=>{if($(id).open)$(id==='agent-roster'?'agent-display-controls':'agent-roster').open=false;invalidate();});
    viewport.addEventListener('pointerdown',e=>{if(!e.target.closest('#agent-roster,#agent-display-controls')){if(!rosterPinned)$('agent-roster').open=false;$('agent-display-controls').open=false;}});
    viewport.addEventListener('keydown',e=>{if(e.key==='Escape'){const panel=['agent-roster','agent-display-controls'].map($).find(p=>p.open);if(panel){e.stopPropagation();panel.open=false;panel.querySelector('summary').focus();}}});
    const prototypes={},assetStates={human:'loading',cow:'loading',horse:'loading'};
    let assetState='loading',disposed=false,quality='auto',effectiveQuality='',renderSize='',pickRaf=0,pendingPick=null;
    try{const saved=localStorage.getItem('codex-office-quality');if(['auto','high','balanced'].includes(saved))quality=saved;}catch(_){}
    function configureQuality(){
      const next=quality==='auto'?(inViewCount>overviewPolicy.exitCount&&controls.getDistance()>(effectiveQuality==='balanced'?20:28)?'balanced':'high'):quality;
      const ratio=Math.min(devicePixelRatio||1,next==='high'?2:quality==='auto'?1.5:1.25);
      if(next!==effectiveQuality||renderer.getPixelRatio()!==ratio){effectiveQuality=next;renderer.setPixelRatio(ratio);composer.setPixelRatio(ratio);ao.enabled=next==='high';renderSize='';}
      if($('agent-quality'))$('agent-quality').value=quality;
    }
    configureQuality();
    $('agent-quality')?.addEventListener('change',e=>{quality=e.target.value;try{localStorage.setItem('codex-office-quality',quality);}catch(_){}configureQuality();resize();});
    const bounds=new T.Box3(),detachedLabels=document.createDocumentFragment(),v=(x=0,y=0,z=0)=>new T.Vector3(x,y,z);
    function mat(color,roughness=.65,metalness=0){const k=color+':'+roughness+':'+metalness;if(!mats.has(k))mats.set(k,new T.MeshStandardMaterial({color,roughness,metalness}));return mats.get(k);}
    function geo(type){if(!geos.has(type))geos.set(type,type==='sphere'?new T.SphereGeometry(1,32,24):type==='cylinder'?new T.CylinderGeometry(1,1,1,24):type==='cone'?new T.ConeGeometry(1,1,24):type==='ring'?new T.TorusGeometry(1,.035,8,64):new T.BoxGeometry(1,1,1));return geos.get(type);}
    function mesh(p,type,size,pos,m,name='',shadow=false){const o=new T.Mesh(geo(type),typeof m==='number'?mat(m):m);o.scale.set(...size);o.position.set(...pos);o.name=name;o.castShadow=shadow;o.receiveShadow=true;p.add(o);return o;}
    const woodNames=new Set(['desktop','coffee-table','coffee-cabinet','coffee-counter','shelf','bookshelf-frame','meeting-table','floor']);
    const fabricNames=new Set(['chair-seat','sofa-seat','sofa-back','sofa-arm','cushion','throw-blanket']);
    function surface(base,kind){
      const key='surface:'+base+':'+kind;if(mats.has(key))return mats.get(key);
      const c=document.createElement('canvas');c.width=512;c.height=512;const ctx=c.getContext('2d'),im=ctx.createImageData(512,512);
      for(let y=0;y<512;y++)for(let x=0;x<512;x++){
        const grain=kind==='wood'?Math.sin(y*.24+Math.sin(x*.016)*2)+.4*Math.sin(y*.83+x*.009):Math.sin(x*Math.PI/2)*Math.sin(y*Math.PI/2);
        const value=Math.round(242+grain*(kind==='wood'?6:9)),i=(y*512+x)*4;im.data.set([value,value,value,255],i);
      }ctx.putImageData(im,0,0);
      const map=new T.CanvasTexture(c);map.colorSpace=T.SRGBColorSpace;map.wrapS=map.wrapT=T.RepeatWrapping;map.anisotropy=Math.min(8,renderer.capabilities.getMaxAnisotropy());
      const m=new T.MeshStandardMaterial({color:base,map,roughness:kind==='wood'?.57:.87});m.userData.ownedMap=true;mats.set(key,m);return m;
    }
    function box(p,w,h,d,x,y,z,m,name='',shadow=false){
      if(typeof m==='number'&&(woodNames.has(name)||fabricNames.has(name)))m=surface(m,woodNames.has(name)?'wood':'fabric');
      if(name&&Math.min(w,h,d)>.025&&!/wall|floor|foundation|window|slat|bar|divider|sticky/.test(name)){
        const radius=Math.min(.055,Math.min(w,h,d)*.23),key='bevel:'+w+':'+h+':'+d;
        if(!geos.has(key))geos.set(key,new T.RoundedBoxGeometry(w,h,d,3,radius));
        const o=new T.Mesh(geos.get(key),typeof m==='number'?mat(m):m);o.position.set(x,y,z);o.name=name;o.castShadow=shadow;o.receiveShadow=true;p.add(o);return o;
      }
      return mesh(p,'box',[w,h,d],[x,y,z],m,name,shadow);
    }
    const ball=(p,w,h,d,x,y,z,m,name='')=>mesh(p,'sphere',[w,h,d],[x,y,z],m,name);
    const cylinder=(p,r,h,x,y,z,m,name='',shadow=false)=>mesh(p,'cylinder',[r,h,r],[x,y,z],m,name,shadow);
    function segment(p,a,b,r,m,name){const start=v(...a),end=v(...b),mid=start.clone().add(end).multiplyScalar(.5);const o=cylinder(p,r,start.distanceTo(end),mid.x,mid.y,mid.z,m,name);o.quaternion.setFromUnitVectors(v(0,1,0),end.sub(start).normalize());return o;}
    // Contoured, indexed meshes: adult jaw/cheek planes and tailored silhouettes,
    // not a stack of scaled spheres. Named profiles are shared between employees.
    function contourGeometry(key,profile,segments=40,sculpt){
      const cache='contour:'+key;if(geos.has(cache))return geos.get(cache);
      const rows=[];
      for(let i=0;i<profile.length-1;i++)for(let j=0;j<3;j++){
        const t=j/3;rows.push(profile[i].map((value,k)=>value+(profile[i+1][k]-value)*t));
      }rows.push(profile.at(-1));
      const positions=[],indices=[];
      for(const [y,rx,rz,zc=0,exponent=2] of rows)for(let j=0;j<segments;j++){
        const angle=j*Math.PI*2/segments,s=Math.sin(angle),c=Math.cos(angle);
        const x=Math.sign(s)*Math.pow(Math.abs(s),2/exponent)*rx;
        let z=Math.sign(c)*Math.pow(Math.abs(c),2/exponent)*rz+zc;
        if(sculpt)z+=sculpt(x,y,Math.max(0,c));positions.push(x,y,z);
      }
      for(let i=0;i<rows.length-1;i++)for(let j=0;j<segments;j++){
        const a=i*segments+j,b=i*segments+(j+1)%segments,c=a+segments,d=b+segments;
        indices.push(a,b,c,b,d,c);
      }
      const bottom=positions.length/3;positions.push(0,rows[0][0],rows[0][3]||0);
      const top=positions.length/3;positions.push(0,rows.at(-1)[0],rows.at(-1)[3]||0);
      for(let j=0;j<segments;j++){indices.push(bottom,(j+1)%segments,j);const a=(rows.length-1)*segments+j,b=(rows.length-1)*segments+(j+1)%segments;indices.push(top,a,b);}
      const geometry=new T.BufferGeometry();geometry.setAttribute('position',new T.Float32BufferAttribute(positions,3));geometry.setIndex(indices);geometry.computeVertexNormals();
      geometry.name=key;geos.set(cache,geometry);return geometry;
    }
    function sculpted(p,key,profile,pos,material,name,segments=40,sculpt){
      const o=new T.Mesh(contourGeometry(key,profile,segments,sculpt),typeof material==='number'?mat(material):material);
      o.position.set(...pos);o.name=name;o.castShadow=true;o.receiveShadow=true;p.add(o);return o;
    }
    function tailoredLimb(p,key,a,b,radii,material,name){
      const start=v(...a),end=v(...b),length=start.distanceTo(end);
      const profile=radii.map(([t,rx,rz])=>[t*length,rx,rz]);
      const o=sculpted(p,key,profile,a,material,name,28);o.quaternion.setFromUnitVectors(v(0,1,0),end.sub(start).normalize());return o;
    }
    function fineCurve(p,key,points,radius,material,name){
      const cache='detail:'+key;
      if(!geos.has(cache))geos.set(cache,new T.TubeGeometry(new T.CatmullRomCurve3(points.map(a=>v(...a))),20,radius,6,false));
      const o=new T.Mesh(geos.get(cache),typeof material==='number'?mat(material):material);o.name=name;p.add(o);return o;
    }
    function hairCap(p,style,color){
      const key='hair-cap:'+style;let geometry=geos.get(key);
      if(!geometry){
        const positions=[],indices=[],rings=18,segments=64;
        for(let i=0;i<=rings;i++)for(let j=0;j<segments;j++){
          const angle=j*Math.PI*2/segments,front=Math.max(0,Math.cos(angle)),side=Math.abs(Math.sin(angle));
          const hairline=style===1?1.84-front*.75:1.86-front*.9+side*.08;
          const phi=.015+(hairline-.015)*i/rings,part=style===0?Math.sin(angle+.6)*.014*Math.sin(phi):0;
          positions.push(Math.sin(angle)*Math.sin(phi)*.179,.012+Math.cos(phi)*.251+part,Math.cos(angle)*Math.sin(phi)*.174-.014);
        }
        for(let i=0;i<rings;i++)for(let j=0;j<segments;j++){const a=i*segments+j,b=i*segments+(j+1)%segments,c=a+segments,d=b+segments;indices.push(a,c,b,b,c,d);}
        geometry=new T.BufferGeometry();geometry.setAttribute('position',new T.Float32BufferAttribute(positions,3));geometry.setIndex(indices);geometry.computeVertexNormals();geos.set(key,geometry);
      }
      const cap=new T.Mesh(geometry,mat(color,.85));cap.name='hair-cap';cap.castShadow=true;p.add(cap);
      if(style===1)sculpted(p,'bob-back',[[-.15,.116,.046],[-.13,.158,.066],[.02,.17,.062],[.12,.138,.044]], [0,0,-.112],color,'bob-hair',48);
      if(style===2){const bun=sculpted(p,'hair-bun',[[-.045,.025,.022],[0,.064,.055],[.055,.068,.06],[.095,.038,.034],[.11,.004,.004]], [0,.035,-.173],color,'tied-hair',40);bun.rotation.x=-.3;}
      const highlight=new T.Color(color).lerp(new T.Color(0xc4a37e),.2).getHex();
      for(let i=0;i<5;i++){
        const x=-.105+i*.045,y=.16-Math.abs(x)*.2;
        fineCurve(p,'hair-strand:'+style+':'+i,[[x,y+.012,.131],[x*.82,.246,.065],[x*.4,.265,-.025],[x*.2,.228,-.107]],.002,highlight,'hair-strand');
      }
    }
    function sculptedHead(p,skin,hair,h){
      const profile=[[-.214,.027,.047,.032],[-.191,.073,.083,.025],[-.153,.114,.107,.011],[-.102,.139,.131,-.003],[-.045,.155,.146,-.009],[.017,.151,.139,-.009],[.065,.148,.144,-.008],[.12,.149,.139,-.014],[.168,.129,.119,-.02],[.206,.087,.08,-.025],[.228,.015,.025,-.026]];
      const gaussian=(x,y,cx,cy,wx,wy)=>Math.exp(-(((x-cx)/wx)**2+((y-cy)/wy)**2));
      const shape=(x,y,front)=>front*(.013*(gaussian(x,y,-.09,-.05,.05,.04)+gaussian(x,y,.09,-.05,.05,.04))-.012*(gaussian(x,y,-.059,.015,.037,.028)+gaussian(x,y,.059,.015,.037,.028))+.014*gaussian(x,y,0,-.155,.06,.045));
      const face=sculpted(p,'adult-face',profile,[0,0,0],mat(skin,.82),'sculpted-face',64,shape);
      const warm=new T.Color(skin).lerp(new T.Color(0xb56f5b),.22).getHex(),lips=new T.Color(skin).lerp(new T.Color(0x934e43),.36).getHex();
      for(const s of [-1,1]){
        const ear=sculpted(p,'ear',[[ -.055,.008,.016],[-.036,.026,.025],[.013,.028,.031],[.049,.015,.016]], [s*.155,-.013,-.005],skin,'ear',28);ear.rotation.z=s*-.14;
        ball(p,.009,.025,.015,s*.178,-.005,.013,warm,'ear-concha');
        const eye=new T.Group();eye.position.set(s*.059,.017,.12);eye.rotation.y=s*.26;p.add(eye);
        ball(eye,.035,.013,.012,0,0,.002,0xebe6dd,'eye-white');
        ball(eye,.010,.010,.0035,-s*.002,-.002,.013,0x536d68,'iris');
        ball(eye,.005,.006,.002,-s*.002,-.002,.016,0x273132,'pupil');
        ball(eye,.0025,.0025,.001,-.003,.002,.018,0xffffff,'eye-highlight');
        for(const upper of [true,false])fineCurve(eye,upper?'upper-lid':'lower-lid',[[-.033,0,.003],[-.018,upper?.014:-.01,.011],[.013,upper?.014:-.01,.011],[.034,0,.003]],upper?.0038:.0028,warm,'eyelid');
        fineCurve(p,'brow:'+s,[[s*.032,.065,.135],[s*.061,.071,.135],[s*.091,.059,.12]],.006,hair,'eyebrow');
      }
      sculpted(p,'nose-bridge',[[-.069,.022,.018,.161],[-.047,.024,.023,.174],[-.018,.018,.025,.163],[.024,.011,.016,.14],[.045,.004,.007,.134]], [0,0,0],skin,'nose-bridge',40);
      for(const s of [-1,1])ball(p,.013,.009,.017,s*.022,-.061,.161,skin,'nose-wing');
      for(const s of [-1,1])ball(p,.006,.003,.004,s*.016,-.069,.174,warm,'nostril');
      fineCurve(p,'upper-lip',[[-.035,-.105,.129],[-.013,-.101,.14],[0,-.105,.145],[.013,-.101,.14],[.035,-.105,.129]],.0035,lips,'upper-lip');
      fineCurve(p,'lower-lip',[[-.033,-.11,.129],[0,-.116,.14],[.033,-.11,.129]],.004,warm,'lower-lip');
      hairCap(p,(h>>>11)%3,hair);
      if((h>>>13)%3===0){
        for(const s of [-1,1]){fineCurve(p,'glasses:'+s,[[s*.023,.035,.156],[s*.036,.048,.159],[s*.085,.043,.147],[s*.096,.017,.14],[s*.084,-.001,.15],[s*.035,.002,.159],[s*.023,.035,.156]],.0042,0x454f51,'glasses');segment(p,[s*.095,.03,.14],[s*.152,.033,-.011],.0037,0x454f51,'glasses-arm');}
        fineCurve(p,'glasses-bridge',[[-.023,.03,.157],[0,.039,.171],[.023,.03,.157]],.0035,0x454f51,'glasses-bridge');
      }
      return face;
    }
    function texture(text,bg='#0f172a',ink='#f8fafc',accent='#6366f1',dots=[]){
      const c=document.createElement('canvas');c.width=512;c.height=128;const ctx=c.getContext('2d');
      ctx.fillStyle=bg;ctx.fillRect(0,0,512,128);
      if(accent){ctx.fillStyle=accent;ctx.fillRect(0,0,12,128);}
      ctx.fillStyle=ink;ctx.font='600 34px system-ui, -apple-system, sans-serif';ctx.textAlign=dots.length?'left':'center';ctx.textBaseline='middle';
      ctx.fillText(text,dots.length?32:256,64,dots.length?350:464);
      if(dots.length){
        const startX=484-(dots.length-1)*24;
        dots.forEach((col,i)=>{ctx.beginPath();ctx.arc(startX+i*24,64,8,0,Math.PI*2);ctx.fillStyle=col;ctx.fill();ctx.lineWidth=2;ctx.strokeStyle='rgba(255,255,255,.35)';ctx.stroke();});
      }
      const t=new T.CanvasTexture(c);t.colorSpace=T.SRGBColorSpace;return t;
    }
    function screenTexture(toolId,bucket,dark){
      const key='scr:'+toolId+':'+bucket+':'+(dark?'d':'l');
      if(textures.has(key))return textures.get(key);
      const tv=toolVisuals[toolId]||toolVisuals.codex;
      const c=document.createElement('canvas');c.width=512;c.height=288;const ctx=c.getContext('2d');
      ctx.fillStyle=dark?'#080d1a':tv.screenBg;ctx.fillRect(0,0,512,288);
      // Top window chrome bar
      ctx.fillStyle='rgba(255,255,255,0.06)';ctx.fillRect(0,0,512,38);
      ['#f87171','#fbbf24','#34d399'].forEach((col,i)=>{ctx.beginPath();ctx.arc(24+i*18,19,5,0,Math.PI*2);ctx.fillStyle=col;ctx.fill();});
      // Tool badge pill
      ctx.fillStyle=tv.hex;ctx.fillRect(92,8,108,22);
      ctx.fillStyle='#ffffff';ctx.font='700 13px ui-monospace, SFMono-Regular, monospace';ctx.textAlign='center';ctx.textBaseline='middle';ctx.fillText(tv.short,146,19);
      const statusPill=bucket==='working'?{t:'ACTIVE',c:'#4f46e5'}:bucket==='waiting'?{t:'WAIT',c:'#f59e0b'}:bucket==='failed'?{t:'ERROR',c:'#ef4444'}:bucket==='dash'?{t:'METRICS',c:'#0ea5e9'}:{t:'IDLE',c:'#475569'};
      ctx.fillStyle=statusPill.c;ctx.fillRect(410,8,86,22);
      ctx.fillStyle='#ffffff';ctx.fillText(statusPill.t,453,19);
      // Code / Dashboard graphics
      if(bucket==='dash'){
        for(let i=0;i<7;i++){
          const bh=40+((i*37+19)%130);
          ctx.fillStyle=i%2?tv.screenInk:'#6366f1';ctx.globalAlpha=.85;
          ctx.fillRect(42+i*62,248-bh,38,bh);
        }
        ctx.globalAlpha=1;
        ctx.strokeStyle=tv.screenInk;ctx.lineWidth=3;ctx.beginPath();
        ctx.moveTo(34,110);ctx.lineTo(130,90);ctx.lineTo(230,132);ctx.lineTo(340,74);ctx.lineTo(474,88);ctx.stroke();
      }else{
        // Sidebar tree
        ctx.fillStyle='rgba(255,255,255,0.04)';ctx.fillRect(0,38,94,250);
        for(let i=0;i<6;i++){ctx.fillStyle=i===1?tv.screenInk:'rgba(255,255,255,0.22)';ctx.fillRect(14,56+i*28,44+(i%3)*12,8);}
        // Code lines
        const barColors=bucket==='failed'?['#f87171','#fca5a5','#ef4444']:bucket==='waiting'?['#fbbf24','#fcd34d',tv.screenInk]:[tv.screenInk,'#e2e8f0','#93c5fd'];
        for(let row=0;row<9;row++){
          const indent=(row%3)*18,len=90+((row*73+31)%230),y=56+row*22;
          ctx.fillStyle=barColors[row%barColors.length];ctx.globalAlpha=bucket==='idle'?.35:.88;
          ctx.fillRect(114+indent,y,Math.min(len,376-indent),9);
        }
        ctx.globalAlpha=1;
        if(bucket==='working'){ctx.fillStyle=tv.screenInk;ctx.fillRect(114,256,14,14);}
        if(bucket==='failed'){ctx.fillStyle='rgba(239,68,68,0.28)';ctx.fillRect(104,234,394,40);ctx.fillStyle='#fecaca';ctx.textAlign='left';ctx.fillText('! Check trace / test output',118,254);}
        if(bucket==='waiting'){ctx.fillStyle='rgba(245,158,11,0.24)';ctx.fillRect(104,234,394,40);ctx.fillStyle='#fde68a';ctx.textAlign='left';ctx.fillText('? Awaiting confirmation',118,254);}
      }
      const t=new T.CanvasTexture(c);t.colorSpace=T.SRGBColorSpace;t.anisotropy=Math.min(4,renderer.capabilities.getMaxAnisotropy());
      textures.set(key,t);return t;
    }
    function groundMaterial(themeKey){
      const key='ground:'+themeKey;if(mats.has(key))return mats.get(key);
      const dark=themeKey!=='day';
      const c=document.createElement('canvas');c.width=512;c.height=512;const ctx=c.getContext('2d');
      ctx.fillStyle=themeKey==='night'?'#0b1121':themeKey==='prison'?'#0d1424':'#e8edf7';ctx.fillRect(0,0,512,512);
      ctx.strokeStyle=dark?'rgba(99,102,241,0.14)':'rgba(99,102,241,0.10)';ctx.lineWidth=2;
      for(let i=0;i<=512;i+=128){ctx.beginPath();ctx.moveTo(i,0);ctx.lineTo(i,512);ctx.stroke();ctx.beginPath();ctx.moveTo(0,i);ctx.lineTo(512,i);ctx.stroke();}
      ctx.strokeStyle=dark?'rgba(148,163,184,0.06)':'rgba(148,163,184,0.08)';ctx.lineWidth=1;
      for(let i=0;i<=512;i+=32){ctx.beginPath();ctx.moveTo(i,0);ctx.lineTo(i,512);ctx.stroke();ctx.beginPath();ctx.moveTo(0,i);ctx.lineTo(512,i);ctx.stroke();}
      const map=new T.CanvasTexture(c);map.colorSpace=T.SRGBColorSpace;map.wrapS=map.wrapT=T.RepeatWrapping;map.repeat.set(36,36);
      const m=new T.MeshStandardMaterial({map,roughness:.92,metalness:0});m.userData.ownedMap=true;mats.set(key,m);return m;
    }
    function sign(p,text,x,y,z,width=3,bg='#0f172a',ink='#f8fafc',accent='#6366f1',dots=[]){
      const label=()=>typeof text==='function'?text():text;
      const o=box(p,width,.7,.028,x,y,z,new T.MeshBasicMaterial({map:texture(label(),bg,ink,accent,dots)}),'sign');o.userData.ownedMaterial=true;
      if(typeof text==='function')o.userData.localize=()=>{o.material.map.dispose();o.material.map=texture(label(),bg,ink,accent,dots);o.material.needsUpdate=true;};
      return o;
    }
    function glow(color){const key='glow:'+color;if(!mats.has(key))mats.set(key,new T.MeshBasicMaterial({color}));return mats.get(key);}
    function localLight(p,x,y,z,color,intensity,range){if(localLightCount>=6)return;const light=new T.PointLight(color,intensity,range,2);light.position.set(x,y,z);light.name='local-illumination';p.add(light);localLightCount++;}
    function setMood(extent=24){
      const prison=mode==='prison',night=!prison&&officeTheme==='night',dark=prison||night;
      const bg=prison?0x0c1322:night?0x090e1c:0xeef2f9;
      scene.background.set(bg);
      scene.fog=T.Fog?new T.Fog(bg,Math.max(42,extent*1.9),Math.max(130,extent*4.4)):null;
      ambient.color.set(prison?0x9db7d9:night?0x93b4f5:0xf8faff);
      ambient.groundColor.set(prison?0x1b2333:night?0x162038:0xcbd5e1);
      ambient.intensity=prison?.45:night?.62:1.18;
      sun.color.set(prison?0xb2c3d6:night?0xc7d2fe:0xfdfbff);
      sun.intensity=prison?.98:night?1.22:2.65;
      fill.color.set(prison?0x8bb0d0:night?0x6366f1:0xdbeafe);
      fill.intensity=prison?.42:night?.52:.85;
      scene.environmentIntensity=prison?.18:night?.25:.42;
      renderer.toneMappingExposure=night?1.12:1.05;
      syncThemeControls();
    }
    function plant(p,x,z,scale=1,dark=false){
      const g=new T.Group();g.position.set(x,0,z);g.scale.setScalar(scale);p.add(g);
      cylinder(g,.22,.44,0,.22,0,dark?0x334155:0xe2e8f0,'ceramic-pot',true);cylinder(g,.195,.018,0,.45,0,0x3f3a32);
      for(let i=0;i<7;i++){const a=i*2.4,y=.8+(i%3)*.16;segment(g,[0,.45,0],[Math.cos(a)*.24,y,Math.sin(a)*.24],.017,0x3b6b52,'stem');const leaf=ball(g,.15,.32,.07,Math.cos(a)*.26,y,Math.sin(a)*.26,[0x2e7d5b,0x3d9470,0x1f6348][i%3],'leaf');leaf.rotation.z=Math.cos(a)*.65;leaf.rotation.y=a;}
    }
    function lounge(p,x,z,dark=false){
      const g=new T.Group();g.name='lounge';g.position.set(x,0,z);p.add(g);
      const sofaCol=dark?0x263248:0x475569,cushCol=dark?0x334155:0x64748b,legCol=0x1e293b;
      box(g,2.8,.3,.95,0,.45,0,sofaCol,'sofa-seat',true);box(g,2.8,.86,.18,0,.79,-.48,sofaCol,'sofa-back',true);
      for(const s of [-1,1]){box(g,.2,.65,1,s*1.35,.67,0,sofaCol,'sofa-arm');for(const zz of [-.35,.35])cylinder(g,.035,.27,s*1.2,.14,zz,legCol);}
      for(const s of [-1,0,1])box(g,.8,.1,.83,s*.87,.65,.04,cushCol,'cushion');
      box(p,2,.06,1,x,.48,z+1.65,dark?0x1e293b:0xd4bfa2,'coffee-table',true);for(const s of [-1,1])box(p,.1,.45,.6,x+s*.7,.23,z+1.65,0x334155);
      box(p,.5,.04,.38,x-.25,.53,z+1.62,dark?0x334155:0xf1f5f9);cylinder(p,.09,.12,x+.45,.56,z+1.55,0xf8fafc);
      for(const [xx,color] of [[-.85,0x6366f1],[.85,0xd97757]]){const cushion=ball(g,.25,.23,.09,xx,.91,-.29,color,'throw-pillow');cushion.rotation.z=xx*.18;}
      box(g,.38,.03,.84,.3,.72,.1,dark?0x4f46e5:0xc7d2fe,'throw-blanket');
      const rug=cylinder(p,1.42,.018,x,.073,z+.83,dark?0x1e293b:0xdbe2ee,'lounge-rug');rug.scale.z=1.9;
    }
    function beanbag(p,x,z,color){
      const g=new T.Group();g.name='beanbag';g.position.set(x,0,z);p.add(g);
      ball(g,.62,.32,.64,0,.38,.08,color,'beanbag-seat');ball(g,.53,.5,.35,0,.66,-.23,color,'beanbag-back');
      cylinder(g,.54,.08,0,.09,.02,0x334155);ball(g,.24,.055,.19,0,.61,.22,0xe2e8f0,'seat-cushion');
    }
    function bookshelf(p,x,z,dark=false){
      const g=new T.Group();g.name='bookshelf';g.position.set(x,0,z);p.add(g);
      box(g,.5,1.75,2.25,0,.92,0,dark?0x1e293b:0x334155,'bookshelf-frame',true);
      for(const y of [.18,.68,1.18,1.72])box(g,.57,.065,2.32,.045,y,0,dark?0x2b3952:0xd8c3a5,'shelf');
      for(let i=0;i<16;i++){const level=Math.floor(i/8),zz=-.9+(i%8)*.22;box(g,.37,.27+(i%3)*.045,.12,.1,.9+level*.53,zz,[0x4f46e5,0xd97757,0x0ea5e9,0x94a3b8][i%4],'book');}
      plant(g,.05,-.55,.7,dark);
    }
    function coffeeBar(p,x,z,dark=false){
      const g=new T.Group();g.name='coffee-bar';g.position.set(x,0,z);p.add(g);
      box(g,3.2,.9,.72,0,.49,0,dark?0x1e293b:0x334155,'coffee-cabinet',true);box(g,3.35,.07,.84,0,.98,0,dark?0x334155:0xf1f5f9,'coffee-counter');
      for(const xx of [-1.04,0,1.04]){box(g,.95,.73,.03,xx,.5,.38,dark?0x26344d:0x475569);box(g,.22,.02,.03,xx,.67,.404,0x94a3b8);}
      box(g,.66,.74,.48,-.63,1.39,0,0x1e293b,'coffee-machine',true);box(g,.53,.27,.032,-.63,1.47,.256,0x0f172a);
      box(g,.12,.03,.02,-.63,1.58,.265,glow(0x38bdf8),'coffee-led');
      box(g,.39,.025,.35,-.63,1.13,.19,0x94a3b8,'coffee-tray');cylinder(g,.055,.12,-.65,1.21,.2,0xf8fafc,'espresso-cup');
      for(const xx of [.32,.56,.8])cylinder(g,.075,.14,xx,1.1,.05,0xf8fafc,'stacked-cup');
      ball(g,.25,.12,.18,1.14,1.09,.09,0x475569,'fruit-bowl');for(const xx of [1.02,1.2,1.32])ball(g,.065,.065,.065,xx,1.21,.06,0xd97757,'fruit');
      sign(g,'STUDIO BAR · ESPRESSO',0,1.91,-.23,2.75,'#0f172a','#f8fafc','#6366f1');
    }
    function meetingNook(p,x,z,dark=false){
      const g=new T.Group();g.name='meeting-nook';g.position.set(x,0,z);p.add(g);
      cylinder(g,.9,.08,0,.83,0,dark?0x25334a:0xdac7ab,'meeting-table',true);cylinder(g,.1,.73,0,.45,0,0x334155);
      for(let i=0;i<3;i++){const a=i*Math.PI*2/3+.35,xx=Math.cos(a)*1.34,zz=Math.sin(a)*1.34;
        const seat=new T.Group();seat.position.set(xx,0,zz);seat.rotation.y=-a+Math.PI/2;g.add(seat);
        const chairColor=[0x4f46e5,0x334155,0xd97757][i];
        cylinder(seat,.27,.09,0,.48,0,chairColor,'meeting-chair');box(seat,.56,.44,.08,0,.73,-.22,chairColor);for(const s of [-1,1])for(const t of [-1,1])segment(seat,[s*.16,.43,t*.16],[s*.2,.07,t*.2],.025,0x475569,'chair-leg');
      }box(g,.4,.015,.3,.18,.88,0,0xf1f5f9,'meeting-notebook');
      cylinder(g,.07,.11,-.25,.92,.1,0xf8fafc,'meeting-cup');
    }
    function gamesTable(p,x,z,dark=false){
      const g=new T.Group();g.name='games-table';g.position.set(x,0,z);p.add(g);
      box(g,2.6,.09,1.55,0,.85,0,dark?0x111a2e:0x1e293b,'ping-pong-table',true);
      box(g,.025,.008,1.53,0,.902,0,glow(0x818cf8));for(const zz of [-.74,.74])box(g,2.56,.008,.023,0,.902,zz,0xe2e8f0);
      for(const xx of [-1.24,1.24])box(g,.023,.008,1.52,xx,.902,0,0xe2e8f0);
      box(g,.025,.14,1.55,0,.98,0,0x6366f1,'table-net');
      for(const xx of [-.83,.83])box(g,.08,.76,1.03,xx,.43,0,0x334155);
      cylinder(g,.13,.025,.71,.94,.23,0xd97757,'paddle');
      box(g,.055,.025,.2,.71,.92,.4,0xd8c3a5,'paddle-handle');ball(g,.037,.037,.037,.45,.94,-.24,0xf8fafc,'table-ball');
    }
    function floorLamp(p,x,z,dark=false){
      cylinder(p,.22,.055,x,.11,z,0x334155,'floor-lamp-base');cylinder(p,.025,2.3,x,1.28,z,0x475569,'floor-lamp');
      mesh(p,'cone',[.3,.42,.3],[x,2.4,z],dark?0x1e293b:0xf1f5f9,'warm-lampshade');
      cylinder(p,.23,.015,x,2.2,z,glow(dark?0xfde68a:0xfef3c7),'lamp-diffuser');
      if(dark)localLight(p,x,2.15,z,0xfbbf24,14,10);
    }
    function roomGeometry(r){
      const g=new T.Group();g.position.set(r.x,0,r.z);architecture.add(g);const prison=mode==='prison',night=!prison&&officeTheme==='night',dark=prison||night;
      g.name=prison?'cell-block':night?'night-office':'casual-office';
      box(g,r.width,.28,r.depth,0,-.15,0,prison?0x1e293b:night?0x0f172a:0xcbd5e1,'foundation',true);
      box(g,r.width-.12,.06,r.depth-.12,0,.025,0,prison?0x334155:night?0x162033:0xe5dfd3,'floor');
      for(let z=-r.depth/2+.5;z<r.depth/2;z+=prison?1.1:.64)box(g,r.width-.18,.004,.012,0,.058,z,prison?0x263242:night?0x1e2c45:0xd6cfc2);
      for(let x=-r.width/2+1;x<r.width/2;x+=prison?1.1:1.6)box(g,.009,.004,r.depth-.18,x,.058,0,prison?0x263242:night?0x1e2c45:0xdad3c6);
      for(const side of ['back','left']){
        const m=mat(prison?0x2b3648:night?0x1a253d:0xf8fafc).clone();m.transparent=true;walls.push({m,r,side});
        if(side==='back')box(g,r.width,2.8,.15,0,1.4,-r.depth/2,m,'back-wall',true);else box(g,.15,2.8,r.depth,-r.width/2,1.4,0,m,'side-wall',true);
      }
      box(g,r.width,.15,.19,0,.12,r.depth/2,prison?0x1e293b:night?0x312e81:0x94a3b8,'cutaway-wall');box(g,.19,.15,r.depth,r.width/2,.12,0,prison?0x1e293b:night?0x312e81:0x94a3b8,'cutaway-wall');
      const glass=new T.MeshStandardMaterial({color:prison?0x64748b:night?0x312e81:0x93c5fd,transparent:true,opacity:night?.45:.32,roughness:.08,metalness:.15,side:T.DoubleSide});
      let owned=false;
      if(!prison)for(let z=-r.depth/2+1.8;z<r.depth/2-1;z+=2.8){
        box(g,.08,1.65,2.32,-r.width/2+.09,1.66,z,night?0x334155:0xe2e8f0,'window-frame');
        const pane=box(g,.095,1.48,2.16,-r.width/2+.13,1.66,z,glass,'window-glass');pane.userData.ownedMaterial=!owned;owned=true;
        box(g,.13,1.65,.055,-r.width/2+.18,1.66,z,night?0x475569:0x64748b,'window-mullion');box(g,.15,.055,2.28,-r.width/2+.18,1.66,z,night?0x475569:0x64748b);
        box(g,.38,.07,2.48,-r.width/2+.24,.81,z,night?0x1e293b:0xf1f5f9,'sill',true);
        box(g,.7,1.4+(Math.abs(z)%2),1.1,-r.width/2-1.1,.7,z,night?0x111a2e:0xdbe2ee,'exterior-building');
      }
      if(!owned)glass.dispose();
      const roomToolDots=[...new Set(r.nodes.map(n=>toolVisual(n).hex))].slice(0,5);
      if(prison){
        for(let z=-r.depth/2+2;z<r.depth/2-1;z+=4.2){
          box(g,.16,.47,1.15,-r.width/2+.09,2.13,z,0x1b2a37,'high-window');
          for(const dz of [-.36,0,.36])box(g,.2,.5,.035,-r.width/2+.18,2.13,z+dz,0x61707b,'window-bar');
          box(g,.08,.02,1.02,-r.width/2+.21,1.95,z,glow(0x7599aa),'window-edge');
        }
        sign(g,'SINGLE CELLS / '+r.name,0,2.17,-r.depth/2+.18,4.8,'#0f172a','#e2e8f0','#818cf8',roomToolDots);
        box(g,1.2,2.17,.17,r.width/2-1.4,1.11,-r.depth/2+.2,0x1e293b,'security-door');
        box(g,.045,.45,.1,r.width/2-1.75,1.06,-r.depth/2+.3,0x94a3b8,'door-handle');
        box(g,1,.08,.12,r.width/2-1.4,2.35,-r.depth/2+.2,glow(0xf59e0b),'exit-light');
        // A few unshadowed local lights keep shader/light cost bounded across projects.
        localLight(g,0,2.6,-r.depth/2+1.7,0xd8b58b,18,9);
        localLight(g,0,2.3,r.depth/2-1.4,0x818cf8,14,10);
        box(g,r.width-1,.015,.07,0,.085,r.depth/2-3.15,glow(0x6366f1),'corridor-guide');
      }else{
        const slatEnd=Math.min(-r.width/2+3.4,r.width/2-3.2);
        for(let x=-r.width/2+.3;x<slatEnd;x+=.18)box(g,.065,2.65,.1,x,1.38,-r.depth/2+.11,night?0x3b3026:0xa68f75,'wood-slat');
        sign(g,r.name.toUpperCase(),0,2.12,-r.depth/2+.13,Math.min(4.6,r.width-2.2),'#0f172a','#f8fafc','#6366f1',roomToolDots);
        if(night)box(g,r.width-.8,.025,.03,0,2.68,-r.depth/2+.14,glow(0x6366f1),'wall-neon-strip');
        box(g,Math.min(2.6,r.width*.28),1.28,.06,r.width/2-Math.min(2.1,r.width*.22),1.65,-r.depth/2+.13,night?0x1e293b:0xffffff,'whiteboard');
        for(let i=0;i<5;i++)box(g,.32,.25,.013,r.width/2-Math.min(2.9,r.width*.3)+i%3*.48,1.65-Math.floor(i/3)*.38,-r.depth/2+.173,[0x818cf8,0x38bdf8,0xfbbf24][i%3],'sticky-note');
        if(r.tier==='mini'){
          floorLamp(g,r.width/2-1.15,r.depth/2-1.25,night);
          plant(g,-r.width/2+1.05,-r.depth/2+1.05,1.25,night);
          plant(g,r.width/2-.9,-r.depth/2+1.1,1.0,night);
          if(night)localLight(g,0,2.5,0,0x818cf8,10,12);
        }else if(r.tier==='mid'){
          coffeeBar(g,-.2,-r.depth/2+1.25,night);
          meetingNook(g,-.4,r.depth/2-1.65,night);
          bookshelf(g,-r.width/2+.5,.6,night);
          floorLamp(g,r.width/2-1.2,r.depth/2-1.6,night);
          plant(g,-r.width/2+1.05,-r.depth/2+1.05,1.35,night);
          plant(g,r.width/2-.85,r.depth/2-1.0,1.05,night);
        }else{
          coffeeBar(g,-.4,-r.depth/2+1.25,night);
          lounge(g,r.width/2-3,r.depth/2-2.8,night);
          gamesTable(g,-r.width/2+3.5,r.depth/2-3.5,night);
          meetingNook(g,-.6,r.depth/2-1.55,night);
          beanbag(g,r.width/2-1.1,r.depth/2-5,0x4f46e5);
          beanbag(g,r.width/2-2.5,r.depth/2-4.5,0xd97757);
          floorLamp(g,r.width/2-1.25,r.depth/2-2.65,night);
          bookshelf(g,-r.width/2+.5,.8,night);
          plant(g,-r.width/2+1,-r.depth/2+4.8,1.5,night);
          plant(g,r.width/2-1,-r.depth/2+1.1,1.1,night);
          plant(g,-r.width/2+1.1,-r.depth/2+1.1,1.35,night);
          plant(g,r.width/2-.8,r.depth/2-1,1.1,night);
          sign(g,'BUILD · SHIP · COLLABORATE',-r.width/2+2.1,2.12,-r.depth/2+.18,2.8,'#1e293b','#e2e8f0','#38bdf8');
        }
      }
      for(const t of r.teams){
        const color=teamColor(t.main.id),rugColor=new T.Color(color).lerp(new T.Color(dark?0x1e293b:0xf1f5f9),dark?.78:.82);
        box(g,t.width-.5,.016,t.depth-.3,t.x,.073,t.z,mat(rugColor.getHex()),'workgroup-rug');
        box(g,t.width-.7,.009,.055,t.x,.091,t.z-t.depth/2+.24,glow(color),'workgroup-border');
        const ws=sign(g,()=>(t.main.kind==='session'?ui('主 Agent'):'Subagent')+' · '+brief(t.main.title,16),t.x,.22,t.z-t.depth/2+.12,2.1,dark?'#1e293b':hex(color),'#ffffff',hex(toolVisual(t.main).color));ws.scale.y=.52;
      }
    }
    function singleCell(g,n,p){
      const cell=new T.Group();cell.name='single-cell';g.add(cell);const width=3.2,depth=3.7;
      box(cell,width,.055,depth,0,.078,-.25,0x334155,'cell-floor');
      for(const side of ['left','right','back']){
        const m=mat(0x3b485e).clone();m.transparent=true;walls.push({m,r:{x:p.x,z:p.z},side});
        if(side==='back')box(cell,width,2.38,.1,0,1.25,-2.05,m,'cell-back-wall',true);
        else box(cell,.1,2.38,depth,side==='left'?-width/2:width/2,1.25,-.25,m,'cell-side-wall',true);
      }
      box(cell,2.35,.27,.57,-.05,.3,-1.58,0x1e293b,'cell-bed',true);
      box(cell,2.28,.1,.53,-.05,.49,-1.58,0x64748b,'mattress');
      box(cell,.47,.09,.47,-.8,.58,-1.58,0xcbd5e1,'bed-pillow');
      box(cell,1.15,.025,.54,.48,.55,-1.58,0x475569,'cell-blanket');
      const front=mat(0x1e293b).clone();front.transparent=true;walls.push({m:front,r:{x:p.x,z:p.z},side:'front'});
      for(const x of [-1.59,1.59])box(cell,.13,2.4,.13,x,1.25,1.61,front,'cell-door-frame',true);
      box(cell,3.28,.15,.17,0,2.47,1.61,front,'cell-lintel',true);
      box(cell,.63,2.2,.07,-1.16,1.19,1.62,front,'cell-door');
      for(const xx of [-1.39,-1.19,-.99])box(cell,.027,.45,.09,xx,1.7,1.66,0x94a3b8,'cell-door-slit');
      box(cell,.12,.035,.13,-.84,1.15,1.69,0xcbd5e1,'cell-lock');
      box(cell,.51,.18,.09,0,2.17,-1.98,0x1e293b,'cell-lamp');
      box(cell,.43,.035,.12,0,2.07,-1.93,glow(0xfde68a),'cell-lamp-diffuser');
      for(let i=0;i<4;i++)box(cell,.31,.028,.025,1.08,1.9+i*.09,-1.985,0x1e293b,'cell-vent');
      const roleSign=sign(cell,()=>n.kind==='session'?ui('主 Agent'):'Subagent',.45,2.46,1.71,1.45,'#0f172a','#e2e8f0',hex(toolVisual(n).color));roleSign.userData.closeupSign=true;
    }
    function buildHeadphones(parentGroup,color){
      const hp=new T.Group();hp.name='studio-headphones';
      const bk='hp-band';if(!geos.has(bk))geos.set(bk,new T.TorusGeometry(.185,.016,8,28,Math.PI));
      const band=new T.Mesh(geos.get(bk),mat(0x1e293b,.35,.4));
      band.position.set(0,.03,-.01);hp.add(band);
      for(const s of [-1,1]){
        const cup=cylinder(hp,.056,.038,s*.185,.01,-.01,0x1e293b,'headphone-cup');cup.rotation.z=Math.PI/2;
        const rim=cylinder(hp,.042,.042,s*.192,.01,-.01,color,'headphone-accent');rim.rotation.z=Math.PI/2;
      }
      parentGroup.add(hp);return hp;
    }
    function employee(n,p,simple){
      const preference=personal.get(n.id),tv=toolVisual(n),dark=isDarkTheme();
      const h=hash(n.id),prison=mode==='prison';
      const autoShirtColor=()=>{const c=new T.Color(tv.shirt);const hsl={};c.getHSL(hsl);c.setHSL((hsl.h+((h%7)-3)*.012+1)%1,Math.min(.72,hsl.s),Math.max(.24,Math.min(.52,hsl.l+(((h>>>3)%5)-2)*.03)));return c.getHex();};
      const shirt=preference.shirt==='auto'?(prison?0xc88350:autoShirtColor()):parseInt(preference.shirt.slice(1),16),skin=skins[(h>>>4)%5],hair=hairs[(h>>>8)%5];
      const g=new T.Group();g.name='employee:'+n.id;g.position.set(p.x,0,p.z);g.userData.agentId=n.id;people.add(g);
      const body=new T.Group();body.name='articulated-person';g.add(body);
      const uniform=mat(shirt).clone();uniform.emissive.set(tv.color);uniform.emissiveIntensity=0;
      const isMain=n.kind==='session';
      const deskColor=prison?0x475569:dark?(isMain?0x24314a:0x1d293e):(isMain?0xd8c3a5:0xe2d3bd);
      const deskW=isMain?2.52:2.18;
      box(g,deskW,.095,1.08,0,.93,.58,deskColor,'desktop',true);
      for(const x of [-deskW/2+.16,deskW/2-.16])for(const z of [.15,1.02])box(g,.065,.87,.065,x,.46,z,dark?0x1e293b:0x475569,'desk-leg',true);
      box(g,deskW-.34,.06,.055,0,.78,.95,dark?0x1e293b:0x64748b,'desk-crossbar');
      if(!prison)box(g,deskW-.12,.26,.028,0,1.06,1.1,dark?0x26344d:0xdbe2ee,'desk-divider');
      // Tool-accented desk mat + slim glowing under-desk strip
      const matCol=new T.Color(tv.color).lerp(new T.Color(dark?0x0f172a:0x1e293b),.72).getHex();
      box(g,1.28,.008,.48,0,.983,.30,matCol,'desk-mat');
      const stripMat=new T.MeshBasicMaterial({color:tv.color,transparent:true,opacity:dark?.78:.45});
      const strip=box(g,deskW-.42,.018,.02,0,.875,.06,stripMat,'desk-accent-strip');strip.userData.ownedMaterial=true;
      const chair=prison?0x475569:dark?0x1e293b:0x2b364a;cylinder(g,.04,.47,0,.33,-.46,0x475569,'gas-lift');
      for(let i=0;i<5;i++){const a=i*Math.PI*2/5;segment(g,[0,.13,-.46],[Math.cos(a)*.4,.1,-.46+Math.sin(a)*.4],.027,0x475569,'chair-base');ball(g,.06,.055,.06,Math.cos(a)*.4,.08,-.46+Math.sin(a)*.4,0x1e293b,'wheel');}
      box(g,.65,.11,.64,0,.61,-.46,chair,'chair-seat',true);ball(g,.36,.38,.09,0,.99,-.76,chair,'chair-back');
      if(isMain){box(g,.34,.15,.07,0,1.44,-.78,chair,'chair-headrest');box(g,.06,.16,.04,0,1.32,-.78,0x475569,'chair-headrest-stem');}
      for(const x of [-.37,.37]){segment(g,[x,.64,-.55],[x,.86,-.25],.018,0x475569,'chair-frame');box(g,.1,.04,.37,x,.86,-.38,chair,'armrest');}
      const trouser=prison?0xb67548:0x2c3647;
      sculpted(body,'seated-hips',[[0,.2,.18],[.04,.235,.205],[.1,.225,.2],[.17,.198,.167]],[0,.64,-.43],trouser,'hips');
      for(const s of [-1,1]){
        tailoredLimb(body,'trouser-thigh',[s*.13,.75,-.37],[s*.19,.66,.04],[[0,.1,.112],[.25,.108,.115],[.75,.085,.086],[1,.075,.082]],trouser,'thigh');
        tailoredLimb(body,'trouser-calf',[s*.19,.66,.02],[s*.19,.18,.16],[[0,.081,.087],[.2,.081,.083],[.5,.067,.077],[.93,.055,.06],[1,.058,.063]],trouser,'shin');
        sculpted(body,'shoe',[[0,.082,.178,.045,3],[.025,.084,.182,.045,3],[.043,.074,.169,.05,3],[.088,.064,.126,.015,3],[.12,.049,.082,-.032,3]], [s*.19,.078,.19],mat(0x1e293b,.45),'leather-shoe',32);
        sculpted(body,'shoe-sole',[[0,.085,.182,.045,3],[.017,.085,.182,.045,3]], [s*.19,.075,.19],0xe2e8f0,'shoe-sole',32);
      }
      const seatedParts=new Set(body.children);
      const shirtMesh=sculpted(body,'tailored-shirt',[[.79,.196,.137,0,2.7],[.84,.213,.144,.007,2.7],[.96,.218,.153,.015,2.6],[1.1,.243,.159,.008,2.5],[1.21,.28,.157,-.005,2.5],[1.25,.269,.149,-.008,2.5],[1.31,.126,.107,0,2]], [0,0,-.42],uniform,'tailored-shirt',48,(x,y,front)=>front*Math.sin((y-.79)*42+Math.abs(x)*8)*.0035);
      shirtMesh.userData.ownedMaterial=true;
      sculpted(body,'neck',[[0,.061,.055],[.04,.058,.054],[.115,.067,.059]], [0,1.285,-.415],skin,'neck',32);
      const trim=new T.Color(shirt).lerp(new T.Color(0xf8fafc),.42).getHex();
      for(const s of [-1,1]){
        const collar=sculpted(body,'shirt-collar',[[0,.027,.008],[.065,.038,.01],[.102,.02,.007]], [s*.048,1.225,-.285],trim,'collar',16);collar.rotation.z=s*.36;collar.rotation.x=.17;
        fineCurve(body,'shoulder-seam:'+s,[[s*.11,1.303,-.415],[s*.204,1.274,-.378],[s*.276,1.23,-.4]],.0028,trim,'shirt-seam');
      }
      box(body,.019,.29,.009,0,1.071,-.244,trim,'shirt-placket');
      for(const y of [.95,1.065,1.182])ball(body,.006,.006,.004,0,y,-.233,0xf1f5f9,'shirt-button');
      if(!prison){fineCurve(body,'shirt-pocket',[[-.17,1.16,-.288],[-.17,1.07,-.276],[-.114,1.062,-.264],[-.096,1.148,-.259]],.0025,trim,'shirt-pocket');}
      const head=new T.Group();head.position.set(0,1.57,-.39);head.name='head';body.add(head);
      const face=sculptedHead(head,skin,hair,h);
      const arms=[],elbows=[],wrists=[];
      for(const s of [-1,1]){
        const arm=new T.Group();arm.position.set(s*.255,1.22,-.4);arm.name=s<0?'left-arm':'right-arm';body.add(arm);arms.push(arm);
        tailoredLimb(arm,'shirt-sleeve:'+s,[0,.025,0],[s*.045,-.235,.11],[[0,.087,.098],[.18,.092,.097],[.52,.076,.08],[.93,.058,.06],[1,.058,.06]],uniform,'shirt-sleeve');
        const elbow=new T.Group();elbow.position.set(s*.045,-.25,.12);elbow.name='elbow-joint';arm.add(elbow);elbows.push(elbow);
        tailoredLimb(elbow,'forearm:'+s,[0,0,0],[-s*.135,.05,.48],[[0,.05,.051],[.25,.056,.054],[.7,.035,.038],[1,.028,.03]],skin,'forearm');
        tailoredLimb(elbow,'rolled-cuff:'+s,[0,0,0],[-s*.009,.003,.037],[[0,.059,.061],[.2,.062,.064],[.8,.062,.064],[1,.059,.061]],trim,'rolled-cuff');
        const wrist=new T.Group();wrist.position.set(-s*.135,.05,.51);wrist.name='wrist-joint';elbow.add(wrist);wrists.push(wrist);
        const hand=sculpted(wrist,'palm',[[0,.027,.022],[.032,.047,.024],[.075,.043,.02],[.095,.036,.016]], [0,0,-.025],skin,'palm',28);hand.rotation.x=Math.PI/2;
        for(let i=0;i<4;i++){const x=(i-1.5)*.023,end=.117-Math.abs(i-1.5)*.013;tailoredLimb(wrist,'finger:'+i,[x,-.008,.059],[x,-.021,end],[[0,.009,.009],[.4,.01,.009],[.7,.008,.008],[1,.004,.005]],skin,'finger');}
        tailoredLimb(wrist,'thumb:'+s,[s*.039,-.001,.018],[s*.057,-.016,.055],[[0,.011,.011],[.55,.012,.01],[1,.007,.007]],skin,'thumb');
      }
      // Bend the upper body around a seated spine, rather than rotating a rigid whole person.
      const upper=new T.Group();upper.name='seated-spine';upper.position.set(0,.82,-.42);
      for(const part of [...body.children])if(!seatedParts.has(part)){part.position.sub(upper.position);upper.add(part);}body.add(upper);
      // Primary tool-branded monitor (+ dual angled secondary screen for Main Agents!)
      const monX=isMain?.22:0;
      cylinder(g,.035,.28,monX,1.1,.85,0x334155,'monitor-stand');box(g,.42,.025,.22,monX,.965,.85,0x475569,'monitor-base');
      const monitor=new T.Group();monitor.position.set(monX,1.33,.85);monitor.rotation.x=-.08;g.add(monitor);
      box(monitor,isMain?1.12:1.06,.62,.042,0,0,0,0x1e293b,'monitor',true);
      const initBucket=n.status==='working'?'working':n.status==='failed'?'failed':['waiting_user','waiting_agents'].includes(n.status)?'waiting':'idle';
      const screenMat=new T.MeshStandardMaterial({map:screenTexture(n.agent_tool||'codex',initBucket,dark),emissive:tv.color,emissiveIntensity:dark?.26:.12,roughness:.42});
      const screen=box(monitor,isMain?1.04:.98,.53,.01,0,0,-.026,screenMat,'screen');screen.userData.ownedMaterial=true;screen.userData.sharedMap=true;
      box(monitor,.16,.055,.009,0,0,.025,tv.color,'back-logo');
      if(isMain&&!simple){
        cylinder(g,.026,.24,-.76,1.08,.68,0x334155,'monitor-stand-side');
        const sideMon=new T.Group();sideMon.position.set(-.76,1.29,.68);sideMon.rotation.set(-.07,.32,0);g.add(sideMon);
        box(sideMon,.74,.46,.036,0,0,0,0x1e293b,'monitor-side',true);
        const sideMat=new T.MeshStandardMaterial({map:screenTexture(n.agent_tool||'codex','dash',dark),emissive:tv.color,emissiveIntensity:dark?.2:.08,roughness:.45});
        const sideScr=box(sideMon,.68,.39,.01,0,0,-.022,sideMat,'screen-side');sideScr.userData.ownedMaterial=true;sideScr.userData.sharedMap=true;
      }
      box(g,.7,.027,.24,0,.998,.19,dark?0x1e293b:0x334155,'keyboard');const keys=[];if(!simple)for(let i=0;i<8;i++)keys.push(box(g,.055,.006,.13,-.28+i*.08,1.015,.19,dark?0x475569:0xcbd5e1,'key'));
      ball(g,.056,.022,.088,.51,1.004,.24,dark?0x334155:0x475569,'mouse');
      if(!simple){cylinder(g,.085,.15,-.88,1.05,.46,dark?0x334155:0xf8fafc,'mug');mesh(g,'ring',[.045,.045,.045],[-.78,1.065,.46],dark?0x334155:0xf8fafc,'mug-handle').rotation.y=Math.PI/2;cylinder(g,.065,.009,-.88,1.13,.46,0x4a3426,'mug-coffee');box(g,.33,.025,.29,.84,.996,.58,dark?0x334155:0xf1f5f9,'notebook');cylinder(g,.11,.025,-deskW/2+.22,.997,.94,0x334155,'lamp-base');segment(g,[-deskW/2+.22,1.01,.94],[-deskW/2+.22,1.55,.94],.014,0x475569,'lamp-stem');mesh(g,'cone',[.12,.11,.12],[-deskW/2+.25,1.55,.89],dark?0x334155:0x1e293b,'lampshade').rotation.x=-.5;}
      if(preference.desk!=='default'){
        const remove=preference.desk==='notebook'?['mug','mug-handle','mug-coffee']:preference.desk==='coffee'?['notebook']:['mug','mug-handle','mug-coffee'];
        for(const child of [...g.children])if(remove.includes(child.name))g.remove(child);
        if(preference.desk==='plant'){
          cylinder(g,.095,.13,-.88,1.045,.46,0xd97757,'custom-plant-pot');
          for(let i=0;i<5;i++){const angle=i*Math.PI*2/5;const leaf=ball(g,.06,.12,.035,-.88+Math.cos(angle)*.06,1.18,.46+Math.sin(angle)*.06,0x10b981,'custom-plant-leaf');leaf.rotation.z=Math.cos(angle)*.5;}
        }else if(preference.desk==='notebook'&&simple)box(g,.33,.025,.29,.84,.996,.58,dark?0x334155:0xf1f5f9,'notebook');
        else if(preference.desk==='coffee'&&simple)cylinder(g,.085,.15,-.88,1.05,.46,dark?0x334155:0xf8fafc,'mug');
      }
      if(preference.nickname){const badge=sign(g,()=>personal.name(n),.58,1.06,.75,.42,'#0f172a','#f8fafc',tv.hex);badge.scale.y=.18;badge.name='custom-desk-name';}
      if(prison)singleCell(g,n,p);
      const team=teamColor(p.team);
      const halo=mesh(g,'ring',[isMain?.86:.62,isMain?.86:.62,isMain?.86:.62],[0,.11,-.35],glow(team),'ownership-halo');halo.rotation.x=-Math.PI/2;
      const ring=mesh(g,'ring',[.82,.82,.82],[0,.095,-.35],dark?0x818cf8:0x4f46e5,'selection-ring');ring.rotation.x=-Math.PI/2;ring.visible=false;
      const lamp=cylinder(g,.063,.04,.82,1.034,.84,statusColors[n.status]||statusColors.unknown,'status-lamp');
      const port=cylinder(g,.063,.035,.82,1.1,.84,glow(team),'relationship-port');
      // Antigravity signature levitating halo ring above head
      let agyHalo=null;
      if((n.agent_tool||'codex')==='antigravity'){
        const agyMat=new T.MeshBasicMaterial({color:0x818cf8,transparent:true,opacity:.68,depthWrite:false});
        agyHalo=new T.Group();agyHalo.position.set(0,2.04,-.4);agyHalo.name='antigravity-halo';agyHalo.userData.nonInteractive=true;
        const rMesh=mesh(agyHalo,'ring',[.26,.26,.26],[0,0,0],agyMat,'agy-halo-ring');rMesh.rotation.x=Math.PI/2;rMesh.userData.ownedMaterial=true;
        const orb=ball(agyHalo,.036,.036,.036,.26,0,0,agyMat,'agy-halo-orb');orb.userData.nonInteractive=true;
        g.add(agyHalo);
      }
      // Subtle non-working attention/failure beacon (amber for waiting_user, red for failed)
      const stateBeacon=new T.Group();stateBeacon.position.set(0,2.02,-.4);stateBeacon.name='state-beacon';stateBeacon.userData.nonInteractive=true;stateBeacon.visible=false;
      const stateBeaconMat=new T.MeshBasicMaterial({color:0xf59e0b,transparent:true,opacity:.75,depthWrite:false});
      const sbRing=mesh(stateBeacon,'ring',[.19,.19,.19],[0,0,0],stateBeaconMat,'state-beacon-ring');sbRing.rotation.x=Math.PI/2;sbRing.userData.ownedMaterial=true;
      ball(stateBeacon,.045,.045,.045,0,.04,0,stateBeaconMat,'state-beacon-dot');
      g.add(stateBeacon);
      const fx=new T.Group();fx.name='working-effects';fx.userData.nonInteractive=true;g.add(fx);fx.visible=false;
      const auraMat=new T.ShaderMaterial({
        uniforms:{tint:{value:new T.Color(tv.accent)},strength:{value:.35}},transparent:true,depthWrite:false,blending:T.AdditiveBlending,
        vertexShader:'varying vec3 surfaceNormal; varying vec3 viewDirection; void main(){vec4 mv=modelViewMatrix*vec4(position,1.0);surfaceNormal=normalize(normalMatrix*normal);viewDirection=-mv.xyz;gl_Position=projectionMatrix*mv;}',
        fragmentShader:'uniform vec3 tint; uniform float strength; varying vec3 surfaceNormal; varying vec3 viewDirection; void main(){float rim=pow(1.0-abs(dot(normalize(surfaceNormal),normalize(viewDirection))),2.5);gl_FragColor=vec4(tint,rim*strength);\n#include <tonemapping_fragment>\n#include <colorspace_fragment>\n}'
      });
      const aura=ball(fx,.42,.70,.31,0,1.05,-.36,auraMat,'working-aura');aura.userData.ownedMaterial=true;
      const energyMat=new T.MeshBasicMaterial({color:tv.color,transparent:true,opacity:.42,depthWrite:false});
      const workRing=mesh(fx,'ring',[1.14,1.14,1.14],[0,.125,-.05],energyMat,'working-ring');workRing.rotation.x=-Math.PI/2;workRing.userData.ownedMaterial=true;
      const signal=new T.Group();signal.position.set(0,2.06,-.4);signal.name='working-beacon';fx.add(signal);
      const orbit=mesh(signal,'ring',[.21,.21,.21],[0,0,0],energyMat,'beacon-orbit');orbit.rotation.x=Math.PI/2;
      const sparks=[];for(let i=0;i<3;i++)sparks.push(ball(signal,.046,.046,.046,0,0,0,energyMat,'working-spark'));
      const microDetails=[],microNames=new Set(['hair-strand','eye-highlight','nostril','upper-lip','lower-lip','shirt-seam','shirt-pocket','shirt-button','finger','thumb']);
      g.traverse(o=>{if(microNames.has(o.name))microDetails.push(o);});
      // Identity alone chooses the coworker: status, role and refresh order never change it.
      const species=preference.species==='auto'?coworkerSpecies[h%coworkerSpecies.length]:preference.species;
      const hasHeadphones=!prison&&species==='human'&&(h>>>15)%5<2;
      if(hasHeadphones)buildHeadphones(head,tv.color);
      const a={id:n.id,node:n,group:g,body,head,upper,uniform,face,shirtMesh,microDetails,detailVisible:true,arms,elbows,wrists,keys,ring,halo,port,lamp,screenMat,screenBucket:initBucket,stripMat,agyHalo,stateBeacon,stateBeaconMat,hasHeadphones,tv,fx,auraMat,energyMat,workRing,signal,sparks,p,appearance:{shirt,skin,hair,species,desk:preference.desk,nickname:preference.nickname},label:null,motion:'none',action:'none',activityLive:false};actors.set(n.id,a);installCharacter(a);return a;
    }
    function installCharacter(a){
      const species=prototypes[a.appearance.species]?a.appearance.species:prototypes.human?'human':null;
      if(!species||a.avatar?.species===species)return;
      const model=T.cloneSkeleton(prototypes[species]),materials=new Map(),parts=[],bones={};let sharedSkeleton;
      const h=hash(a.id),style=(h>>>13)%3,glasses=(h>>>8)%3===0;
      model.name='blender-employee';
      model.traverse(o=>{
        if(o.isBone)bones[o.name]=o;
        if(/_LOD[01]$/.test(o.name)){
          const hair=o.name.match(/Hair(\d)/),eligible=(!hair||Number(hair[1])===style)&&(!o.name.includes('Glasses')||glasses);
          parts.push({object:o,lod:o.name.endsWith('LOD0')?0:1,eligible});
          o.visible=eligible&&o.name.endsWith('LOD0');
        }
        if(!o.isMesh)return;
        // GLB primitives and both LODs use one rig. SkeletonUtils clones the
        // skeleton per mesh; reunify compatible clones to update it only once.
        if(o.isSkinnedMesh){if(!sharedSkeleton)sharedSkeleton=o.skeleton;else if(o.skeleton.bones.every((b,i)=>b===sharedSkeleton.bones[i]))o.skeleton=sharedSkeleton;}
        o.castShadow=true;o.receiveShadow=true;
        const tint=original=>{
          if(materials.has(original))return materials.get(original);
          const m=original.clone(),name=original.name;
          if(species==='human'&&name==='MAT_Skin')m.color.set(a.appearance.skin);
          if(name==='MAT_Shirt'){m.color.set(a.appearance.shirt);m.emissive.set(a.tv.color);m.emissiveIntensity=0;a.uniform=m;}
          if(name==='MAT_ShirtTrim')m.color.set(a.appearance.shirt).lerp(new T.Color(0xe2e8f0),.24);
          if(name==='MAT_Trousers')m.color.set(mode==='prison'?0x966342:0x273244);
          if(species==='human'&&name==='MAT_Hair')m.color.set(a.appearance.hair);
          if(m.map)m.map.anisotropy=Math.min(8,renderer.capabilities.getMaxAnisotropy());
          materials.set(original,m);return m;
        };
        o.material=Array.isArray(o.material)?o.material.map(tint):tint(o.material);
        if(o.name==='SM_Employee_Skin_LOD0')a.face=o;
        if(o.name==='SM_Employee_Shirt_LOD0')a.shirtMesh=o;
      });
      // Dispose only the fallback's owned materials; shared contour geometries
      // remain cached for a later loading failure, never per-employee duplicates.
      if(a.avatar)for(const m of a.avatar.materials.values())m.dispose();
      clear(a.body);a.body.add(model);
      a.avatar={model,materials,parts,bones,lod:0,species};a.microDetails=[];
      a.head=bones.rig_head;a.upper=bones.rig_spine;
      a.arms=['L','R'].map(s=>bones['rig_arm_'+s]);a.elbows=['L','R'].map(s=>bones['rig_elbow_'+s]);a.wrists=['L','R'].map(s=>bones['rig_wrist_'+s]);
      if(a.hasHeadphones&&species==='human'&&a.head){const hp=buildHeadphones(a.head,a.tv.color);hp.position.set(0,.02,0);}
      const beaconY=species==='human'?2.08:2.34;
      a.signal.position.y=beaconY;
      if(a.agyHalo)a.agyHalo.position.y=beaconY-.03;
      if(a.stateBeacon)a.stateBeacon.position.y=beaconY-.04;
      renderer.shadowMap.needsUpdate=true;
    }
    for(const species of coworkerSpecies)window.CodexOfficeAssets.load(species).then(value=>{
      if(disposed)return;prototypes[species]=value;assetStates[species]='ready';assetState=assetStates.human;
      for(const a of actors.values())installCharacter(a);invalidate();
    }).catch(error=>{
      if(disposed)return;assetStates[species]='fallback';assetState=assetStates.human;
      host.dataset.assetError=species+': '+error.message;invalidate();
    });
    function plan(nodes){
      const groups=new Map();for(const n of nodes){if(!groups.has(n.project_id))groups.set(n.project_id,[]);groups.get(n.project_id).push(n);}const result=[];
      for(const [id,list] of [...groups].sort((a,b)=>a[0].localeCompare(b[0]))){
        const byId=new Map(list.map(n=>[n.id,n])),mains=list.filter(n=>n.kind==='session').sort((a,b)=>a.created_at-b.created_at||a.id.localeCompare(b.id));
        const owner=n=>{let x=n;const seen=new Set();while(x&&x.kind!=='session'&&!seen.has(x.id)){seen.add(x.id);x=byId.get(x.parent_agent_id);}return x?.kind==='session'?x.id:null;};
        const pods=mains.map(main=>({main,workers:list.filter(n=>n.kind==='subagent'&&owner(n)===main.id)}));
        for(const n of list)if(n.kind==='subagent'&&!owner(n))pods.push({main:n,workers:[]});
        const cols=Math.min(3,Math.max(1,Math.ceil(Math.sqrt(pods.length)))),teams=[],placements=new Map();let rowZ=0,maxW=0;
        for(let i=0;i<pods.length;i+=cols){let x=0,rowD=0;for(const p of pods.slice(i,i+cols)){
          const dark=mode==='prison',pitch=dark?3.7:2.9,rowPitch=dark?4.25:3.4;
          // Large teams form a compact pod rather than a three-seat-wide corridor.
          const wc=p.workers.length<3?2:Math.min(6,Math.max(3,Math.ceil(Math.sqrt(p.workers.length*rowPitch/pitch))));
          const width=dark?(p.workers.length?wc*pitch+.6:4.6):Math.max(6.1,wc*pitch+.4),depth=(dark?4.1:3.25)+Math.ceil(p.workers.length/wc)*rowPitch,t={...p,width,depth,x:x+width/2,z:rowZ+depth/2};teams.push(t);rowD=Math.max(rowD,depth);
          placements.set(p.main.id,{x:t.x,z:rowZ+(dark?2.3:1.45),team:p.main.id});
          p.workers.forEach((n,j)=>placements.set(n.id,{x:t.x+(j%wc-(wc-1)/2)*pitch,z:rowZ+(dark?6.55:4.8)+Math.floor(j/wc)*rowPitch,team:p.main.id}));x+=width+.65;
        }maxW=Math.max(maxW,x-.65);rowZ+=rowD+.8;}
        for(const p of placements.values()){p.x-=maxW/2;p.z-=rowZ/2+(mode==='prison'?1.1:list.length<=2?.45:.95);}for(const t of teams){t.x-=maxW/2;t.z-=rowZ/2+(mode==='prison'?1.1:list.length<=2?.45:.95);}
        // Scale room footprint cleanly to project team size so 1–2 person studios stay cohesive.
        const tier=mode==='prison'?'prison':list.length<=2?'mini':list.length<=6?'mid':'full';
        const minW=tier==='prison'?8:tier==='mini'?8.6:tier==='mid'?10.8:12.2;
        const minD=tier==='prison'?8:tier==='mini'?8.2:tier==='mid'?10.4:11.8;
        const padW=tier==='prison'?2.7:tier==='mini'?2.6:tier==='mid'?3.2:3.7;
        const padD=tier==='prison'?4.9:tier==='mini'?4.2:tier==='mid'?5.6:6.8;
        result.push({id,name:list[0].project,tier,width:Math.max(minW,maxW+padW),depth:Math.max(minD,rowZ+padD),teams,placements,nodes:list,x:0,z:0});
      }
      // Evaluate stable shelf layouts; similarly sized rooms share a row. Do not
      // sort by activity: a status refresh must not move someone's workplace.
      const ordered=[...result].sort((a,b)=>b.depth-a.depth||b.width-a.width||a.id.localeCompare(b.id));
      let best=null;
      for(let cols=1;cols<=Math.max(1,Math.ceil(Math.sqrt(result.length))+1);cols++){
        let z=0,width=0;const placed=[];
        for(let i=0;i<ordered.length;i+=cols){const row=ordered.slice(i,i+cols),depth=Math.max(...row.map(r=>r.depth));let x=0;for(const r of row){placed.push({r,x:x+r.width/2,z:z+r.depth/2});x+=r.width+2.4;}width=Math.max(width,x-2.4);z+=depth+2.4;}
        const depth=Math.max(1,z-2.4),score=width*depth+.25*(width-depth)**2;
        if(!best||score<best.score)best={score,placed};
      }
      for(const {r,x,z}of best.placed){r.x=x;r.z=z;}return result;
    }
    function clear(group){const skeletons=new Set();group.traverse(o=>{if(o.isSkinnedMesh)skeletons.add(o.skeleton);if(o.isLight)o.dispose();if(o.userData.ownedGeometry)o.geometry.dispose();if(o.userData.ownedMaterial){if(!o.userData.sharedMap)o.material.map?.dispose();o.material.dispose();}});for(const s of skeletons)s.dispose();group.clear();}
    function clearOverview(){for(const part of overviewParts){part.mesh.dispose();part.mesh.material.dispose();}overviewPeople.clear();overviewParts=[];overviewActors=[];}
    function clearArchitectureBatches(){for(const mesh of architectureBatches)mesh.dispose();architectureBatches=[];}
    function batchArchitecture(){
      if(actors.size<48)return;architecture.updateMatrixWorld(true);const batches=new Map();
      architecture.traverse(o=>{
        if(!o.isMesh||o.isSkinnedMesh||Array.isArray(o.material)||o.material.transparent||o.userData.ownedMaterial||o.userData.localize||o.name==='studio-ground')return;
        const key=[o.geometry.id,o.material.id,o.castShadow,o.receiveShadow,o.renderOrder].join(':');
        if(!batches.has(key))batches.set(key,[]);batches.get(key).push(o);
      });
      for(const objects of batches.values()){
        if(objects.length<4)continue;const first=objects[0],batch=new T.InstancedMesh(first.geometry,first.material,objects.length);
        batch.name='architecture-batch';batch.castShadow=first.castShadow;batch.receiveShadow=first.receiveShadow;batch.renderOrder=first.renderOrder;
        objects.forEach((o,i)=>{batch.setMatrixAt(i,o.matrixWorld);o.removeFromParent();});batch.computeBoundingSphere();architecture.add(batch);architectureBatches.push(batch);
      }
    }
    function buildOverview(){
      clearOverview();overviewActors=[...actors.values()];if(actors.size<=overviewPolicy.enterCount)return;
      const dark=isDarkTheme();
      // Keep fast BoxGeometry InstancedMesh overview for dense wide views; align palette & tool-colored screens.
      const specs=[
        ['desk',[2.18,.1,1.08],[0,.93,.58],()=>mode==='prison'?0x475569:dark?0x222f47:0xdccab0],
        ['leg-left',[.08,.87,.08],[-.9,.46,.58],()=>0x475569],
        ['leg-right',[.08,.87,.08],[.9,.46,.58],()=>0x475569],
        ['chair',[.65,.15,.64],[0,.61,-.46],()=>0x2b364a],
        ['chair-back',[.65,.5,.12],[0,.92,-.76],()=>0x2b364a],
        ['body',[.44,.6,.32],[0,1.04,-.4],a=>a.appearance.shirt],
        ['head',[.36,.43,.34],[0,1.58,-.39],a=>a.appearance.species==='cow'?0xe8ddc8:a.appearance.species==='horse'?0x9b653e:a.appearance.skin],
        ['snout',[.28,.21,.2],[0,1.51,-.61],a=>a.appearance.species==='cow'?0xd5a999:0x795133,a=>a.appearance.species!=='human'],
        ['ear-left',[.15,.2,.09],[-.23,1.81,-.38],a=>a.appearance.species==='cow'?0xe8ddc8:0x9b653e,a=>a.appearance.species!=='human'],
        ['ear-right',[.15,.2,.09],[.23,1.81,-.38],a=>a.appearance.species==='cow'?0xe8ddc8:0x9b653e,a=>a.appearance.species!=='human'],
        ['monitor',[1.06,.62,.045],[0,1.32,.85],()=>0x1e293b],
        ['screen',[.98,.53,.012],[0,1.32,.82],a=>a.tv.color],
        ['status',[.14,.09,.14],[.82,1.04,.84],a=>statusColors[a.node.status]||statusColors.unknown],
      ];
      if(mode==='prison')specs.push(['cell-floor',[3.2,.055,3.7],[0,.078,-.25],()=>0x53616d],['cell-bed',[2.35,.4,.57],[-.05,.3,-1.58],()=>0x7c8789],['cell-post-left',[.13,2.4,.13],[-1.59,1.25,1.61],()=>0x293945],['cell-post-right',[.13,2.4,.13],[1.59,1.25,1.61],()=>0x293945],['cell-lintel',[3.28,.15,.17],[0,2.47,1.61],()=>0x293945]);
      for(const [name,size,offset,color,eligible=()=>true] of specs){
        const material=new T.MeshStandardMaterial({color:0xffffff,roughness:.8}),instanced=new T.InstancedMesh(geo('box'),material,actors.size);
        instanced.name='overview-'+name;instanced.frustumCulled=false;instanced.userData.overview=true;instanced.receiveShadow=true;overviewPeople.add(instanced);
        overviewParts.push({mesh:instanced,size,offset,color,eligible});
      }
    }
    function inspectedId(){return document.activeElement?.closest('.agent-3d-person')?.dataset.nodeId||hovered||selected;}
    function scaleLevel(){return Math.round(fitDistance/Math.max(1,controls.getDistance())*100);}
    function employeeScreenHeight(a){
      // Project the seated character's stable bounds in CSS pixels. Depth keeps
      // top-down views readable too; framing a project never changes this metric.
      const species=a.avatar?.species||'human',top=species==='human'?1.85:2.4;let low=Infinity,high=-Infinity;
      for(const x of [-.5,.5])for(const y of [.08,top])for(const z of [-.85,.4]){
        projectedCorner.copy(a.group.position);projectedCorner.x+=x;projectedCorner.y+=y;projectedCorner.z+=z;projectedCorner.project(camera);
        low=Math.min(low,projectedCorner.y);high=Math.max(high,projectedCorner.y);
      }
      return (high-low)*host.clientHeight*.5;
    }
    function updateVisibility(){
      viewMatrix.multiplyMatrices(camera.projectionMatrix,camera.matrixWorldInverse);frustum.setFromProjectionMatrix(viewMatrix);
      const inspected=inspectedId();overviewCount=0;culledCount=0;inViewCount=0;
      for(const a of actors.values()){
        actorSphere.center.copy(a.group.position).add(v(0,1,0));actorSphere.radius=mode==='prison'?3:2;
        a.inView=frustum.intersectsSphere(actorSphere);
        a.screenHeight=a.inView?employeeScreenHeight(a):0;if(a.inView)inViewCount++;
      }
      if(inViewCount>overviewPolicy.enterCount)crowdedView=true;else if(inViewCount<=overviewPolicy.exitCount)crowdedView=false;
      for(const a of actors.values()){
        const center=a.group.position.clone().add(v(0,1.57,-.39)),top=projection(center.clone().add(v(0,.24,0))),bottom=projection(center.clone().add(v(0,-.21,0)));
        const pixels=Math.hypot(top.x-bottom.x,top.y-bottom.y);
        if(!crowdedView||!overviewParts.length)a.small=false;
        else if(a.inView){if(a.screenHeight<overviewPolicy.simplifyBelow)a.small=true;else if(a.screenHeight>overviewPolicy.detailAbove)a.small=false;}
        a.overview=Boolean(a.small&&a.id!==inspected);
        const detail=a.inView&&!a.overview;
        if(detail&&!a.group.parent){people.add(a.group);renderer.shadowMap.needsUpdate=true;}
        else if(!detail&&a.group.parent){people.remove(a.group);renderer.shadowMap.needsUpdate=true;}
        a.group.visible=detail;
        if(!a.inView)culledCount++;else if(a.overview)overviewCount++;
        if(!detail){a.label.hidden=true;if(a.motion!=='none')pose(a,0,false);continue;}
        const show=pixels>=(a.detailVisible?21:27);
        if(show!==a.detailVisible){a.detailVisible=show;for(const part of a.microDetails)part.visible=show;}
        if(a.avatar){const lod=show?0:1;if(lod!==a.avatar.lod){a.avatar.lod=lod;for(const part of a.avatar.parts)part.object.visible=part.eligible&&part.lod===lod;renderer.shadowMap.needsUpdate=true;}}
      }
      for(const part of overviewParts){
        let index=0;for(const a of overviewActors){
          if(!a.inView||!a.overview||!part.eligible(a))continue;
          instanceTransform.position.copy(a.group.position).add(v(...part.offset));instanceTransform.scale.set(...part.size);instanceTransform.updateMatrix();
          part.mesh.setMatrixAt(index,instanceTransform.matrix);part.mesh.setColorAt(index,instanceColor.set(part.color(a)));index++;
        }
        part.mesh.count=index;part.mesh.instanceMatrix.needsUpdate=true;if(part.mesh.instanceColor)part.mesh.instanceColor.needsUpdate=true;
        // Raycasting uses the same packed instance ordering as the matrices.
        part.mesh.userData.actorIds=overviewActors.filter(a=>a.inView&&a.overview&&part.eligible(a)).map(a=>a.id);
        part.mesh.computeBoundingSphere();
      }
      host.dataset.overview=overviewCount>0?'true':'false';
      updateEdgeVisibility();
    }
    function updateEdgeVisibility(){
      const inspected=inspectedId();
      for(const e of edgeObjects){const edge=e.group.userData.edge,a=actors.get(edge.source),b=actors.get(edge.target);
        const visibleEndpoints=a?.inView&&b?.inView,inspectedIncoming=e.highlighted&&edge.target===inspected&&b?.inView;
        e.group.visible=e.allowed&&Boolean(visibleEndpoints||inspectedIncoming||e.active&&b?.inView)&&(!(a?.overview||b?.overview)||e.highlighted||e.active&&!b?.overview);
      }
    }
    function rebuild(nodes){
      host.dataset.ready='loading';
      teamProjects.clear();for(const n of nodes)teamProjects.set(n.id,n.project_id);
      for(const a of actors.values())if(a.avatar)for(const m of a.avatar.materials.values())m.dispose();
      for(const a of actors.values())people.add(a.group);
      clearOverview();clearArchitectureBatches();clear(architecture);clear(people);clear(links);for(const w of walls)w.m.dispose();walls=[];actors.clear();labels.replaceChildren();projectLabels=[];localLightCount=0;hovered='';crowdedView=false;rooms=plan(nodes);setMood();
      for(const r of rooms){roomGeometry(r);for(const n of r.nodes){
        const local=r.placements.get(n.id);if(!local)continue;const a=employee(n,{...local,x:r.x+local.x,z:r.z+local.z},nodes.length>50);
        const el=document.createElement('article');el.className='agent-node agent-3d-person '+n.kind;el.dataset.nodeId=n.id;const button=document.createElement('button');button.className='agent-node-select';button.dataset.selectAgent=n.id;el.append(button);labels.append(el);a.label=el;
      }const el=document.createElement('button');el.type='button';el.className='agent-project-region agent-3d-project';el.dataset.canvasProject=r.id;el.setAttribute('aria-label',ui('定位办公区：')+r.name);el.title=r.name;el.innerHTML='<span class="agent-project-caption">'+ui('项目办公区')+'</span><strong>'+esc(r.name)+'</strong><small>'+r.nodes.filter(n=>n.kind==='session').length+ui(' 主 Agent / ')+r.nodes.filter(n=>n.kind==='subagent').length+' Subagents</small>';el.addEventListener('click',()=>focusProject(r.id));labels.append(el);projectLabels.push({el,room:r,point:v(r.x,.2,r.z+r.depth/2+.7)});}
      buildOverview();
      batchArchitecture();
      bounds.makeEmpty();for(const r of rooms){bounds.expandByPoint(v(r.x-r.width/2-1.5,-.3,r.z-r.depth/2));bounds.expandByPoint(v(r.x+r.width/2,3.4,r.z+r.depth/2));}if(bounds.isEmpty())bounds.set(v(-4,0,-4),v(4,3,4));
      const center=bounds.getCenter(v()),size=bounds.getSize(v()),extent=Math.max(size.x,size.z,12);
      setMood(extent);
      // Grounded architectural studio campus floor beneath project rooms
      const gSize=Math.max(120,extent*4.2),themeKey=mode==='prison'?'prison':officeTheme;
      const ground=mesh(architecture,'box',[gSize,.04,gSize],[center.x,-.31,center.z],groundMaterial(themeKey),'studio-ground',false);
      ground.userData.nonInteractive=true;
      sun.target.position.copy(center);sun.position.copy(center).add(v(-extent*.6,extent*1.2,extent*.8));
      Object.assign(sun.shadow.camera,{left:-extent,right:extent,top:extent,bottom:-extent,far:extent*5});sun.shadow.camera.updateProjectionMatrix();renderer.shadowMap.needsUpdate=true;
      host.dataset.employeeCount=String(actors.size);host.dataset.projectCount=String(rooms.length);host.dataset.mode=mode;
    }
    function edges(data){
      clear(links);edgeObjects=[];
      const darkLinks=isDarkTheme();
      const sorted=[...data.edges].sort((a,b)=>(a.source+':'+a.kind+':'+a.target).localeCompare(b.source+':'+b.kind+':'+b.target));
      const fans=new Map();for(const e of sorted){const key=e.source+':'+e.kind;if(!fans.has(key))fans.set(key,[]);fans.get(key).push(e.target);}
      for(const e of sorted){
        const a=actors.get(e.source),b=actors.get(e.target);if(!a||!b)continue;
        const state=e.kind==='collaboration'?'recorded':data.states.get(e.target)||'unknown';
        const color=e.kind==='delegation'?(darkLinks?0xf0b864:0xb96a13):e.kind==='subagent'?(darkLinks?0x79a8ff:0x244fe0):0xad95c3;
        const p=a.group.position.clone().add(v(.82,1.12,.84)),q=b.group.position.clone().add(v(.82,1.12,.84));
        const fan=fans.get(e.source+':'+e.kind),lane=fan.indexOf(e.target)-(fan.length-1)/2;
        const apex=(e.kind==='delegation'?(mode==='prison'?3.05:2.6):e.kind==='subagent'?(mode==='prison'?2.9:1.86):3.15)+Math.min(3,Math.abs(lane))*.085;
        const direction=q.clone().sub(p);direction.y=0;direction.normalize();const side=v(-direction.z,0,direction.x);
        // A stable fan-out and two tangential handles avoid sharp knots and
        // overlapping parallel tubes. Native and cross-chat routes retain their meaning.
        const bend=(e.kind==='subagent'?.22:.34)+lane*.2;
        const first=p.clone().lerp(q,.26).addScaledVector(side,bend),last=p.clone().lerp(q,.74).addScaledVector(side,bend);first.y=apex;last.y=apex;
        const curve=new T.CubicBezierCurve3(p,first,last,q),length=curve.getLength(),group=new T.Group();group.name=e.kind+':'+e.source+'→'+e.target;group.userData.edge=e;group.userData.nonInteractive=true;
        const radius=e.kind==='delegation'?.034:.028;
        const tubeMat=new T.MeshBasicMaterial({color,transparent:true,opacity:1,depthWrite:false,toneMapped:false});
        const geometry=new T.TubeGeometry(curve,64,radius,8,false);
        const tube=new T.Mesh(geometry,tubeMat);tube.name='relationship-ribbon';tube.userData.ownedGeometry=true;tube.userData.ownedMaterial=true;group.add(tube);
        // Solid energized tubes are reserved for a currently working endpoint.
        // Inactive ownership remains a lightweight dashed route on inspection.
        const dashMat=new T.LineDashedMaterial({color:mode==='prison'?0x8c9ba9:0x5c687b,dashSize:.32,gapSize:.24,transparent:true,opacity:.44,depthWrite:false,toneMapped:false});
        const dashed=new T.Line(new T.BufferGeometry().setFromPoints(curve.getPoints(96)),dashMat);dashed.computeLineDistances();dashed.name='relationship-inactive';dashed.userData.ownedGeometry=true;dashed.userData.ownedMaterial=true;group.add(dashed);
        const sheenMat=new T.MeshBasicMaterial({color,transparent:true,opacity:0,depthWrite:false,toneMapped:false});
        const sheen=new T.Mesh(new T.TubeGeometry(curve,64,radius*3.25,8,false),sheenMat);sheen.name='relationship-sheen';sheen.visible=false;sheen.userData.ownedGeometry=true;sheen.userData.ownedMaterial=true;group.add(sheen);
        const arrowMat=new T.MeshBasicMaterial({color,toneMapped:false});
        const arrow=mesh(group,'cone',[.055,.15,.055],curve.getPointAt(.9).toArray(),arrowMat,'relationship-arrow');arrow.userData.ownedMaterial=true;
        arrow.quaternion.setFromUnitVectors(v(0,1,0),curve.getTangentAt(.9).normalize());
        const pulse=new T.Group();pulse.name='activity-flow';pulse.visible=false;group.add(pulse);
        const flowMat=new T.MeshBasicMaterial({color:0xf3f8ff,transparent:true,opacity:1,depthWrite:false,toneMapped:false});
        const point=ball(pulse,.048,.048,.048,0,0,0,flowMat,'flow-head');point.userData.ownedMaterial=true;
        const haloMat=new T.MeshBasicMaterial({color,transparent:true,opacity:.28,depthWrite:false,toneMapped:false});
        const flowHalo=ball(pulse,.12,.12,.12,0,0,0,haloMat,'flow-halo');flowHalo.userData.ownedMaterial=true;
        const trail=[];for(let i=0;i<3;i++){const m=new T.MeshBasicMaterial({color:0xd6e7ff,transparent:true,opacity:.72-i*.18,depthWrite:false,toneMapped:false});const dot=ball(pulse,.029-i*.005,.029-i*.005,.029-i*.005,0,0,0,m,'flow-tail');dot.userData.ownedMaterial=true;trail.push(dot);}
        links.add(group);
        edgeObjects.push({group,tube,tubeMat,dashed,dashMat,sheen,sheenMat,pulse,point,flowHalo,trail,curve,length,state,kind:e.kind,color,radius,apex,lane,highlighted:false,active:false});
      }
    }
    function emphasize(){
      const id=document.activeElement?.closest('.agent-3d-person')?.dataset.nodeId||hovered||selected,chain=new Set(id?[id]:[]);
      if(id){
        const down=[id],up=[id],seenDown=new Set(),seenUp=new Set();
        while(down.length){const current=down.pop();if(seenDown.has(current))continue;seenDown.add(current);for(const e of edgeObjects)if(e.kind!=='collaboration'&&e.group.userData.edge.source===current){chain.add(e.group.userData.edge.target);down.push(e.group.userData.edge.target);}}
        while(up.length){const current=up.pop();if(seenUp.has(current))continue;seenUp.add(current);for(const e of edgeObjects)if(e.kind!=='collaboration'&&e.group.userData.edge.target===current){chain.add(e.group.userData.edge.source);up.push(e.group.userData.edge.source);}}
      }
      for(const e of edgeObjects){
        const edge=e.group.userData.edge;e.highlighted=Boolean(id&&chain.has(edge.source)&&chain.has(edge.target));
        const downstream=actors.get(edge.target)?.node;e.downstreamStatus=downstream?.status||'unknown';
        e.active=Boolean(motion&&observation==='live'&&e.kind!=='collaboration'&&e.downstreamStatus==='working'&&!downstream?.archived);
        e.allowed=linkMode==='all'||e.highlighted||linkMode==='active'&&e.active;
        e.tube.visible=e.active;e.dashed.visible=!e.active;
        e.tubeMat.opacity=id&&!e.highlighted?.45:1;
        e.dashMat.opacity=id?(e.highlighted?.9:.13):.44;
        e.dashMat.color.setHex(e.highlighted?e.color:mode==='prison'?0x8c9ba9:0x5c687b);
        e.sheen.visible=e.active;e.sheenMat.opacity=e.active?(id&&!e.highlighted?.06:.18):0;
        e.group.children.find(x=>x.name==='relationship-arrow').visible=e.active||e.highlighted;
        if(!e.active)e.pulse.visible=false;
      }
      updateEdgeVisibility();
      for(const a of actors.values()){a.halo.visible=!id||chain.has(a.id);a.ring.visible=a.id===id;a.label.classList.toggle('inspected',a.id===id);a.label.classList.toggle('relation-dim',Boolean(id&&!chain.has(a.id)));}
      const trace=$('agent-3d-trace');trace.hidden=!id;
      if(id&&actors.has(id)){
        const a=actors.get(id),n=a.node,owner=actors.get(a.p.team),incoming=edgeObjects.find(e=>e.group.userData.edge.target===id&&e.kind!=='collaboration');
        const label=x=>x.node.kind==='subagent'?'Subagent · '+x.node.agent_name:ui('主 Agent · ')+x.node.title;
        const start=incoming?actors.get(incoming.group.userData.edge.source):null;
        let text=start?label(start)+' → '+label(a):label(a);
        if(n.kind==='subagent'&&owner&&owner.node.kind==='session'&&start?.id!==owner.id)text=label(owner)+' → '+text;
        if(trace.title!==text)trace.innerHTML='<i class="'+(n.kind==='subagent'?'native':'business')+'"></i><span>'+esc(text)+'</span>';
        trace.title=text;
      }
      invalidate();
    }
    function projection(point){const p=point.clone().project(camera);return {x:(p.x*.5+.5)*host.clientWidth,y:(-p.y*.5+.5)*host.clientHeight,shown:p.z<1&&p.z>-1&&Math.abs(p.x)<1.1&&Math.abs(p.y)<1.1};}
    function projectLabelsToScreen(){
      const positions=[...actors.values()].filter(a=>a.group.visible).map(a=>({a,p:projection(a.group.position.clone().add(v(0,mode==='prison'?2.75:a.avatar&&a.avatar.species!=='human'?2.48:2.16,-.4)))}));
      const focusedId=document.activeElement?.closest('.agent-3d-person')?.dataset.nodeId;
      const controlStrip=viewport.querySelector('.agent-controls'),captionTop=(controlStrip?.offsetTop||12)+(controlStrip?.offsetHeight||44)+10;
      const width=Math.min(host.clientWidth<600?190:224,host.clientWidth-24),height=108,fullRects=[],occupied=[],heads=positions.map(({a})=>({id:a.id,...projection(a.head.getWorldPosition(v()))})),priority=a=>a.id===hovered||a.id===focusedId?0:a.id===selected?1:a.node.kind==='session'?2:3;
      const h=host.getBoundingClientRect(),overlaps=(a,b,gap=6)=>a.left<b.right+gap&&a.right>b.left-gap&&a.top<b.bottom+gap&&a.bottom>b.top-gap;
      const hud=[...viewport.querySelectorAll('.agent-controls,.agent-3d-quickbar,.agent-zoom,.agent-roster>summary,.agent-roster[open]>.agent-roster-panel,.agent-display-controls>summary,.agent-display-controls[open]>.agent-display-panel,.agent-canvas-footer,.agent-3d-heading,#agent-detail:not([hidden])')].filter(el=>el.getClientRects().length).map(el=>{const r=el.getBoundingClientRect();return{left:r.left-h.left,right:r.right-h.left,top:r.top-h.top,bottom:r.bottom-h.top};});
      const clamped=(x,y)=>{x=Math.max(width/2+8,Math.min(x,host.clientWidth-width/2-8));y=Math.max(captionTop+height,Math.min(y,host.clientHeight-66));return{left:x-width/2,right:x+width/2,top:y-height,bottom:y,x,y};};
      const maxFull=labelMode==='quiet'?0:labelMode==='detailed'?4:controls.getDistance()>35?1:3;
      const leaders=[];
      // A macro canvas cannot fit every sentence. Colliding captions become compact status bubbles, never fake agents.
      for(const {a,p} of positions.sort((x,y)=>priority(x.a)-priority(y.a)||x.a.id.localeCompare(y.a.id))){
        const inspected=a.id===hovered||a.id===focusedId||a.id===selected,isWorking=a.node.status==='working';
        const wantsFull=inspected||isWorking&&p.shown&&fullRects.length<maxFull;
        const candidates=(wantsFull?[[0,0],[-width*.65,0],[width*.65,0],[0,-height-12],[-width,0],[width,0],[0,height+18]]:[[0,0]]).map(([x,y])=>clamped(p.x+x,p.y+y));
        const clear=r=>!hud.some(b=>overlaps(r,b))&&!fullRects.some(b=>overlaps(r,b))&&(inspected||!heads.some(h=>h.id!==a.id&&h.shown&&h.x>r.left-10&&h.x<r.right+10&&h.y>r.top-10&&h.y<r.bottom+10));
        const place=wantsFull?candidates.find(clear):null,rect=place||candidates[0];
        const full=inspected||isWorking&&p.shown&&Boolean(place)&&fullRects.length<maxFull;
        a.label.dataset.bubbleSize=full?'full':'compact';
        if(full&&p.shown)fullRects.push(rect);
        const x=full?rect.x:Math.max(10,Math.min(p.x,host.clientWidth-10)),y=full?rect.y:Math.max(captionTop+16,Math.min(p.y,host.clientHeight-66));
        const compact={left:x-54,right:x+54,top:y-24,bottom:y};
        const collision=occupied.some(r=>overlaps(compact,r))||hud.some(r=>overlaps(compact,r))||p.x<82||p.x>host.clientWidth-82||p.y<captionTop+26||p.y>host.clientHeight-72;
        a.label.dataset.density=!inspected&&!full&&(collision||labelMode==='quiet')?'dot':'label';
        a.label.dataset.labelMode=labelMode;
        if(p.shown&&a.label.dataset.bubble!=='none')occupied.push(full?rect:a.label.dataset.density==='dot'?{left:x-7,right:x+7,top:y-14,bottom:y}:compact);
        a.label.style.transform='translate('+x.toFixed(1)+'px,'+y.toFixed(1)+'px)';a.label.hidden=!p.shown;
        if(full&&p.shown&&Math.hypot(x-p.x,y-p.y)>24){const startY=p.y<rect.top?rect.top:y;leaders.push('<line x1="'+x.toFixed(1)+'" y1="'+startY.toFixed(1)+'" x2="'+p.x.toFixed(1)+'" y2="'+p.y.toFixed(1)+'"/><circle cx="'+p.x.toFixed(1)+'" cy="'+p.y.toFixed(1)+'" r="2"/>');}
      }
      const leaderSvg=$('agent-label-leaders'),markup=leaders.join('');if(leaderMarkup!==markup){leaderMarkup=markup;leaderSvg.innerHTML=markup;}
      const projectRects=[];
      for(const {el,point} of projectLabels){const p=projection(point),w=el.offsetWidth||Math.min(240,host.clientWidth-24),height=el.offsetHeight||66,x=Math.max(w/2+8,Math.min(p.x,host.clientWidth-w/2-8)),r={left:x-w/2,right:x+w/2,top:p.y-height,bottom:p.y};el.style.transform='translate('+x.toFixed(1)+'px,'+p.y.toFixed(1)+'px)';el.hidden=!p.shown||r.top<captionTop||hud.some(b=>overlaps(r,b))||fullRects.some(b=>overlaps(r,b))||projectRects.some(b=>overlaps(r,b));if(!el.hidden)projectRects.push(r);}
      $('agent-zoom-label').textContent=scaleLevel()+'%';
    }
    function pose(a,time,enabled){
      const working=a.activityLive,typing=enabled&&working,waitUser=enabled&&a.node.status==='waiting_user',waitAgents=enabled&&a.node.status==='waiting_agents',waiting=waitUser||waitAgents,failed=a.node.status==='failed',seed=(hash(a.id)%31)*.31;
      const phase=time*9.2+seed,cycle=(time+hash(a.id)%7)%7.8;
      a.motion=typing?'typing':waiting?'waiting':'none';
      a.action=typing?(cycle>6.8?'using_mouse':cycle>5.5?'reviewing':'typing'):waiting?'waiting':'none';
      // Living spine posture: active typing lean, attentive waiting_user lift, slumped failed posture, subtle idle breath when live loop is running
      const spineX=typing?(.065+Math.sin(time*1.6+seed)*.024):waitUser?(-.03+Math.sin(time*1.8+seed)*.015):failed?.075:enabled?Math.sin(time*1.1+seed)*.01:0;
      const spineZ=typing?Math.sin(time*.9+seed)*.022:waitAgents?Math.sin(time*.8+seed)*.018:0;
      a.upper.rotation.set(spineX,0,spineZ);
      a.upper.position.y=.82+(typing?Math.sin(time*2.0+seed)*.009:enabled?Math.sin(time*1.15+seed)*.004:0);
      // Expressive head motion per state (reviewing checks dual monitors, waiting_user looks up attentively, waiting_agents scans peers)
      const headX=typing?(a.action==='reviewing'?.09+Math.sin(time*1.5)*.05:.04+Math.sin(time*1.4)*.035):waitUser?-.12+Math.sin(time*2.2)*.03:failed?.16:0;
      const headY=typing?(a.action==='reviewing'?(a.node.kind==='session'?-.22+Math.sin(time*1.1)*.24:Math.sin(time*.9)*.14):Math.sin(time*.75+seed)*.09):waitUser?Math.sin(time*1.4)*.08:waitAgents?Math.sin(time*.95+seed)*.26:enabled?Math.sin(time*.45+seed)*.05:0;
      a.head.rotation.set(headX,headY,failed?.08:0);
      for(let i=0;i<2;i++){
        const tap=phase+i*Math.PI;
        a.arms[i].rotation.set(typing?Math.sin(tap)*.048:0,typing&&i===1&&a.action==='using_mouse'?.48+Math.sin(time*3)*.048:0,typing?Math.sin(tap*.7)*.028:0);
        a.elbows[i].rotation.x=typing?(a.action==='typing'?-.085-Math.sin(tap)*.085:-.03):0;
        a.wrists[i].rotation.x=typing&&a.action==='typing'?.11+Math.sin(tap)*.095:0;
        a.wrists[i].rotation.z=typing&&a.action==='using_mouse'&&i===1?Math.sin(time*4.5)*.045:0;
      }
      for(let i=0;i<a.keys.length;i++)a.keys[i].position.y=1.015-(typing&&a.action==='typing'&&(i+Math.floor(time*9))%4===0?.005:0);
      const pulse=typing?.65+Math.sin(time*2.4)*.2:.65,dark=isDarkTheme();
      a.fx.visible=working;a.uniform.emissiveIntensity=working?.035+pulse*.045:0;
      a.auraMat.uniforms.strength.value=working?pulse*(controls.getDistance()<10?.05:.13):0;a.energyMat.opacity=working?.32+pulse*.16:0;
      a.workRing.scale.setScalar(1.14+(typing?Math.sin(time*2.4)*.09:0));
      a.signal.rotation.y=typing?time*1.05:0;
      for(let i=0;i<a.sparks.length;i++){const angle=i*Math.PI*2/3+(typing?time*2.1:0);a.sparks[i].position.set(Math.cos(angle)*.21,typing?Math.sin(time*2.2+i)*.042:0,Math.sin(angle)*.21);}
      if(a.agyHalo){a.agyHalo.rotation.y=enabled?time*.95:0;a.agyHalo.position.y=(a.avatar?.species==='human'||!a.avatar?2.05:2.31)+(enabled?Math.sin(time*1.9+seed)*.028:0);}
      if(a.stateBeacon){
        const showAlert=observation==='live'&&(a.node.status==='waiting_user'||failed)&&!working;
        a.stateBeacon.visible=showAlert;
        if(showAlert){a.stateBeaconMat.color.setHex(failed?0xef4444:0xf59e0b);a.stateBeacon.scale.setScalar(1+(enabled?Math.sin(time*3.2)*.12:0));}
      }
      if(a.stripMat)a.stripMat.opacity=working?(dark?.95:.75):(dark?.55:.28);
      a.screenMat.emissiveIntensity=working?(dark?.65+pulse*.3:.42+pulse*.2):(dark?.22:.1);
      a.label.dataset.motion=a.motion;a.label.dataset.action=a.action;
    }
    function frame(time=0){
      raf=0;if(!visible||lost||document.hidden)return;const enabled=motion&&observation==='live'&&!reduced.matches;
      let cameraMoved=false;
      if(glide){
        const t=Math.min(1,(performance.now()-glide.start)/glide.duration),ease=1-Math.pow(1-t,3);
        camera.position.lerpVectors(glide.fromPos,glide.toPos,ease);
        controls.target.lerpVectors(glide.fromTarget,glide.toTarget,ease);
        const prev=controls.enableDamping;controls.enableDamping=false;controls.update();controls.enableDamping=prev;
        cameraMoved=true;if(t>=1)glide=null;
      }else if(dampingActive){
        prevCamPos.copy(camera.position);prevCamTarget.copy(controls.target);
        controls.update();
        if(camera.position.distanceToSquared(prevCamPos)>1e-8||controls.target.distanceToSquared(prevCamTarget)>1e-8)cameraMoved=true;
        else dampingActive=false;
      }
      const layoutChanged=dirty||cameraMoved;
      if(layoutChanged){
        camera.updateMatrixWorld();updateVisibility();
        if(quality==='auto'){const before=effectiveQuality;configureQuality();if(before!==effectiveQuality)resize();}
      }
      const animate=Boolean(glide||dampingActive)||enabled&&([...actors.values()].some(a=>a.group.visible&&['working','waiting_agents','waiting_user'].includes(a.node.status))||edgeObjects.some(e=>e.group.visible&&e.active));
      if(layoutChanged||!animate||time-lastFrame>32){
        for(const a of actors.values())if(a.group.visible)pose(a,time/1000,enabled);
        for(const e of edgeObjects){
          const inspecting=selected||hovered||document.activeElement?.closest('.agent-3d-person');
          e.sheenMat.opacity=e.active?(inspecting&&!e.highlighted?.06:enabled?.17+Math.sin(time/1000*3.4)*.065:.17):0;
          e.pulse.visible=e.group.visible&&enabled&&e.active&&(!inspecting||e.highlighted);
          if(e.pulse.visible){
            // Arc-length progress keeps speed smooth on both short and long curves.
            const progress=(time/1000*.85/Math.max(1,e.length)+hash(e.group.name)%19/19)%1;
            e.point.position.copy(e.curve.getPointAt(progress));e.flowHalo.position.copy(e.point.position);
            for(let i=0;i<e.trail.length;i++){const t=progress-(i+1)*.22/Math.max(1,e.length);e.trail[i].visible=t>=0;if(t>=0)e.trail[i].position.copy(e.curve.getPointAt(t));}
          }
        }
        if(layoutChanged){for(const w of walls){const outside=w.side==='back'?camera.position.z<w.r.z:w.side==='front'?camera.position.z>w.r.z:w.side==='right'?camera.position.x>w.r.x:camera.position.x<w.r.x;w.m.opacity=outside?(controls.getDistance()<12?.035:.12):1;w.m.depthWrite=!outside;}
        if(mode==='prison')people.traverse(o=>{if(o.userData.closeupSign)o.visible=controls.getDistance()>=9;});}
        portraitFill.intensity=isDarkTheme()&&controls.getDistance()<10?.85:0;
        portraitFill.position.copy(camera.position);portraitFill.target.position.copy(controls.target);
        // Camera-independent animation does not redo label collision/layout or LOD.
        renderer.info.reset();composer.render();renderedFrames++;if(layoutChanged)projectLabelsToScreen();dirty=false;lastFrame=time;host.dataset.ready=Object.values(assetStates).includes('loading')?'loading':'true';
      }if(animate&&!raf)raf=requestAnimationFrame(frame);
    }
    function invalidate(){dirty=true;if(!raf&&visible&&!lost)raf=requestAnimationFrame(frame);}
    function resize(){const w=host.clientWidth,h=host.clientHeight;if(!w||!h)return;const key=w+':'+h+':'+renderer.getPixelRatio();if(key!==renderSize){renderSize=key;renderer.setSize(w,h,false);composer.setSize(w,h);ao.setSize(Math.round(w),Math.round(h));camera.aspect=w/h;camera.updateProjectionMatrix();}const strip=viewport.querySelector('.agent-controls');const top=(strip?.offsetTop||12)+(strip?.offsetHeight||44)+10;$('agent-roster').style.top=top+'px';const qb=$('agent-3d-quickbar');if(qb)qb.style.top=w>760?top+'px':'';viewport.style.setProperty('--office-panel-height',Math.max(100,h-top-100)+'px');invalidate();}
    function fit(framing=bounds){
      if(cameraPreset==='desk'){cameraPreset='iso';$('agent-camera').value=cameraPreset;}
      resize();const center=framing.getCenter(v()),direction=(cameraPreset==='top'?v(0,1,.16):v(.72,.88,1)).normalize(),inset=viewport.querySelector('.agent-controls')?.offsetHeight||44,usable=Math.max(.35,1-(inset+80)/Math.max(1,host.clientHeight));
      controls.target.copy(center);camera.position.copy(center).addScaledVector(direction,30);camera.lookAt(center);camera.updateMatrixWorld();const tan=Math.tan(camera.fov*Math.PI/360),right=v().setFromMatrixColumn(camera.matrixWorld,0),up=v().setFromMatrixColumn(camera.matrixWorld,1);let distance=8;
      for(const x of [framing.min.x,framing.max.x])for(const y of [framing.min.y,framing.max.y])for(const z of [framing.min.z,framing.max.z]){const p=v(x,y,z).sub(center);distance=Math.max(distance,Math.abs(p.dot(right))/(tan*camera.aspect)+p.dot(direction),Math.abs(p.dot(up))/(tan*usable)+p.dot(direction));}
      fitDistance=distance;controls.maxDistance=Math.max(200,distance*5);camera.far=Math.max(1000,distance*10);camera.updateProjectionMatrix();
      controls.target.copy(center).addScaledVector(up,distance*tan*inset/Math.max(1,host.clientHeight)*.2);camera.position.copy(controls.target).addScaledVector(direction,distance);snapControls();controls.saveState();invalidate();
    }
    function zoom(f){userNavigated=true;if(glide){camera.position.copy(glide.toPos);controls.target.copy(glide.toTarget);glide=null;}controls.dollyIn(1/f);snapControls();invalidate();}
    function pan(x,y){userNavigated=true;if(glide){camera.position.copy(glide.toPos);controls.target.copy(glide.toTarget);glide=null;}controls.pan(x,y);snapControls();invalidate();}
    function focusProject(id){const r=rooms.find(r=>r.id===id);if(!r)return;rememberView();userNavigated=true;fit(new T.Box3(v(r.x-r.width/2,-.2,r.z-r.depth/2),v(r.x+r.width/2,3.4,r.z+r.depth/2)));}
    function setCameraPreset(value){
      rememberView();cameraPreset=value;userNavigated=true;
      if(value==='desk'){
        const a=actors.get(selected)||[...actors.values()].find(a=>a.activityLive)||actors.values().next().value;
        if(a){controls.target.copy(a.group.position).add(v(0,1.02,0));camera.position.copy(controls.target).add(v(.72,.54,1).normalize().multiplyScalar(5));snapControls();invalidate();}
      }else fit();
    }
    $('agent-camera')?.addEventListener('change',e=>setCameraPreset(e.target.value));
    controls.addEventListener('start',()=>{glide=null;dampingActive=true;userNavigated=true;invalidate();});
    function focus(id,opts={}){
      const a=actors.get(id);if(!a)return;rememberView();userNavigated=true;tooltip.hidden=true;hovered='';emphasize();
      const cur=committedCamera(),offset=cur.pos.clone().sub(cur.target),distance=opts.closeup?5.2:Math.min(offset.length(),12);
      const dir=opts.closeup?v(.72,.54,1).normalize():offset.normalize();
      const target=a.group.position.clone().add(v(0,1.02,0));
      if(opts.closeup){cameraPreset='desk';if($('agent-camera'))$('agent-camera').value='desk';}
      const nextPos=target.clone().addScaledVector(dir,distance);
      if(opts.animate)flyTo(nextPos,target,340);
      else{camera.position.copy(nextPos);controls.target.copy(target);snapControls();invalidate();}
    }
    function hit(e){
      const r=renderer.domElement.getBoundingClientRect();pointer.set((e.clientX-r.left)/r.width*2-1,-(e.clientY-r.top)/r.height*2+1);raycaster.setFromCamera(pointer,camera);
      // Preserve the picked silhouette while hover replaces it with a taller animal rig.
      const current=actors.get(hovered);if(current?.small&&current.inView){actorSphere.center.copy(current.group.position).add(v(0,1.58,-.39));actorSphere.radius=.35;if(raycaster.ray.intersectsSphere(actorSphere))return current.id;}
      const targets=[...actors.values()].filter(a=>a.group.visible).map(a=>a.group);for(const part of overviewParts)if(['overview-head','overview-body','overview-desk'].includes(part.mesh.name))targets.push(part.mesh);
      const hits=raycaster.intersectObjects(targets,true),picked=hits.find(h=>{if(h.object.material?.transparent&&h.object.material.opacity<.3)return false;let o=h.object;while(o){if(!o.visible||o.userData.nonInteractive)return false;o=o.parent;}return true;});
      if(!picked)return '';if(picked.object.userData.overview)return picked.object.userData.actorIds[picked.instanceId]||'';let o=picked.object;while(o&&!o.userData.agentId)o=o.parent;return o?.userData.agentId||'';
    }
    function hint(id,x,y){const a=actors.get(id);if(!a){tooltip.hidden=true;return;}const owner=actors.get(a.p.team),tinfo=window.CodexWorkspace?.toolInfo?.(a.node.agent_tool||'codex')||{label:'Codex',color:'#10a37f'},role=(a.node.kind==='subagent'?'Subagent · '+a.node.agent_name:ui('独立会话 · 主 Agent'));const ownership=a.node.kind==='subagent'?(owner?.node.kind==='session'?ui('归属主 Agent：')+owner.node.title:ui('归属主 Agent 待确认')):ui('独立会话；会话间连接为业务委托');tooltip.innerHTML='<span><b class="agent-tool-chip" style="--tool-color:'+tinfo.color+'">'+esc(tinfo.label)+'</b> '+esc(role)+'</span><strong>'+esc(a.node.task_summary)+'</strong><small>'+esc(ownership)+'</small><small>'+esc(a.node.status_label)+' · '+esc(a.node.model)+'</small>';tooltip.hidden=false;tooltip.style.left=Math.max(10,Math.min(x+16,viewport.clientWidth-260))+'px';tooltip.style.top=Math.max(10,Math.min(y+12,viewport.clientHeight-155))+'px';}
    renderer.domElement.addEventListener('pointerdown',e=>{const pan=viewport.dataset.spacePan==='true'||e.shiftKey||e.button!==0;pointerStart={x:e.clientX,y:e.clientY,id:e.pointerId,agent:pan?'':hit(e)||hovered,pan};});
    renderer.domElement.addEventListener('pointerup',e=>{if(pointerStart&&!pointerStart.pan&&pointerStart.id===e.pointerId&&Math.hypot(e.clientX-pointerStart.x,e.clientY-pointerStart.y)<6){const id=pointerStart.agent||hit(e);if(actors.has(id))onSelect(id);}pointerStart=null;});
    renderer.domElement.addEventListener('pointercancel',()=>{pointerStart=null;});
    function cancelPick(){cancelAnimationFrame(pickRaf);pickRaf=0;pendingPick=null;}
    renderer.domElement.addEventListener('pointermove',e=>{
      if(e.buttons){cancelPick();tooltip.hidden=true;return;}pendingPick={clientX:e.clientX,clientY:e.clientY};
      // Coalesce high-frequency pointer events without dropping the final hover.
      if(!pickRaf)pickRaf=requestAnimationFrame(()=>{pickRaf=0;const p=pendingPick;pendingPick=null;if(!p||!visible||lost||disposed)return;const id=hit(p),r=host.getBoundingClientRect();if(id!==hovered){hovered=id;emphasize();}renderer.domElement.style.cursor=id?'pointer':'grab';hint(id,p.clientX-r.left,p.clientY-r.top);});
    });
    renderer.domElement.addEventListener('pointerleave',()=>{cancelPick();tooltip.hidden=true;hovered='';emphasize();});
    labels.addEventListener('pointerover',e=>{const el=e.target.closest('[data-node-id]');if(el){const r=el.getBoundingClientRect(),h=host.getBoundingClientRect();hovered=el.dataset.nodeId;emphasize();hint(el.dataset.nodeId,r.x-h.x,r.y-h.y);}});
    labels.addEventListener('click',e=>{const el=e.target.closest('.agent-3d-person');if(el&&!e.target.closest('button,a,input'))onSelect(el.dataset.nodeId);});
    labels.addEventListener('pointerout',e=>{if(e.relatedTarget?.closest?.('[data-node-id]')===e.target.closest('[data-node-id]'))return;tooltip.hidden=true;hovered='';emphasize();});controls.addEventListener('change',invalidate);
    labels.addEventListener('focusin',emphasize);labels.addEventListener('focusout',emphasize);
    renderer.domElement.addEventListener('webglcontextlost',e=>{e.preventDefault();lost=true;cancelAnimationFrame(raf);raf=0;host.dataset.ready='lost';$('agent-3d-error').hidden=false;});
    renderer.domElement.addEventListener('webglcontextrestored',()=>{lost=false;$('agent-3d-error').hidden=true;renderer.shadowMap.needsUpdate=true;invalidate();});
    const resizeObserver=new ResizeObserver(resize);resizeObserver.observe(host);
    const mediaChange=()=>{for(const a of actors.values())pose(a,0,false);host.dataset.motion=motion&&!reduced.matches?'live':'paused';invalidate();};reduced.addEventListener('change',mediaChange);
    const visibilityChange=()=>{if(document.hidden){cancelAnimationFrame(raf);raf=0;}else invalidate();};document.addEventListener('visibilitychange',visibilityChange);
    function update(data){
      lastUpdateData=data;
      const signature=data.mode+'|'+officeTheme+'|'+personal.revision+'|'+data.nodes.map(n=>[n.id,n.project_id,n.agent_tool||'codex',parent(n)].join(':')).join('|'),changed=signature!==topology,first=!topology,sceneChanged=mode!==data.mode;mode=data.mode;selected=data.selected;motion=data.motion;observation=data.observation||'offline';
      if(sceneChanged||changed&&data.fit){viewHistory.length=0;$('agent-view-back').disabled=true;}
      if(changed){topology=signature;rebuild(data.nodes);}
      syncThemeControls();
      if(localeStamp!==i18n.locale){
        localeStamp=i18n.locale;architecture.traverse(o=>o.userData.localize?.());for(const a of actors.values())a.group.traverse(o=>o.userData.localize?.());
        for(const {el,room:r}of projectLabels){el.querySelector('.agent-project-caption').textContent=ui('项目办公区');el.querySelector('small').textContent=r.nodes.filter(n=>n.kind==='session').length+ui(' 主 Agent / ')+r.nodes.filter(n=>n.kind==='subagent').length+' Subagents';el.setAttribute('aria-label',ui('定位办公区：')+r.name);}
        renderer.domElement.setAttribute('aria-label',ui('可旋转的三维 Agent 办公空间'));tooltip.hidden=true;
      }
      const edgeKey=data.edges.map(e=>e.source+':'+e.target+':'+e.kind+':'+data.states.get(e.target)).join('|');if(changed||links.userData.key!==edgeKey){edges(data);links.userData.key=edgeKey;}
      const dark=isDarkTheme();
      for(const n of data.nodes){
        const a=actors.get(n.id);if(!a)continue;a.node=n;a.activityLive=observation==='live'&&n.status==='working';a.ring.visible=n.id===selected;a.lamp.material=mat(statusColors[n.status]||statusColors.unknown);
        const nextBucket=a.activityLive?'working':n.status==='failed'?'failed':['waiting_user','waiting_agents'].includes(n.status)?'waiting':'idle';
        if(nextBucket!==a.screenBucket){a.screenBucket=nextBucket;a.screenMat.map=screenTexture(n.agent_tool||'codex',nextBucket,dark);a.screenMat.needsUpdate=true;}
        a.label.dataset.status=n.status;a.label.classList.toggle('selected',n.id===selected);a.label.classList.toggle('dim',data.related&&!data.related.has(n.id));a.label.classList.toggle('context',!data.wanted.has(n.id));
        const button=a.label.querySelector('.agent-node-select'),name=personal.get(n.id).nickname||(n.kind==='subagent'?n.agent_name:brief(n.title,26));
        a.label.dataset.teamId=a.p.team;a.label.style.setProperty('--team-color',hex(teamColor(a.p.team)));
        const isActive=['working','waiting_agents','waiting_user'].includes(n.status);
        const status=observation!=='live'&&isActive?({offline:ui('离线记录'),paused:ui('暂停观察'),stale:ui('观察待确认')}[observation]||ui('最后记录')):n.status==='working'?ui('执行中'):n.status==='waiting_agents'?ui('等待代理'):n.status==='waiting_user'?ui('等待确认'):n.status==='failed'?ui('本轮失败'):n.status_label;
        a.label.dataset.bubble=isActive&&observation!=='live'?'recorded':n.status==='working'?'working':['waiting_agents','waiting_user'].includes(n.status)?'waiting':n.status==='failed'?'failed':'none';
        a.label.dataset.observation=observation;
        const dotColor=isActive&&observation!=='live'?statusColors.unknown:statusColors[n.status]||statusColors.unknown;
        a.label.style.setProperty('--observed-color',hex(dotColor));
        const tinfo=window.CodexWorkspace?.toolInfo?.(n.agent_tool||'codex')||{short:'Codex',color:'#10a37f'};
        const caption=[i18n.locale,name,n.kind,n.project,status,n.task_summary,n.current_activity,tinfo.short].join('|');
        if(caption!==a.caption){
          a.caption=caption;button.innerHTML='<span class="agent-person-header"><i class="agent-person-dot" style="background:'+hex(dotColor)+'"></i><b class="agent-tool-chip" style="--tool-color:'+tinfo.color+'">'+esc(tinfo.short)+'</b><b class="agent-role-tag">'+(n.kind==='subagent'?'Sub':ui('主'))+'</b><span class="agent-person-title">'+esc(name)+'</span><span class="agent-bubble-project">'+esc(brief(n.project,18))+'</span><span class="agent-bubble-status">'+esc(status)+'</span><span class="agent-work-indicator" aria-hidden="true"><i></i><i></i><i></i></span></span><strong class="agent-bubble-task">'+esc(brief(n.task_summary||n.title,54))+'</strong><small class="agent-bubble-activity">'+esc(brief(n.current_activity,32))+ui(' · 记录观察</small>');
        }
        button.setAttribute('aria-label',(n.kind==='subagent'?'Subagent · ':ui('主 Agent · '))+n.title+' · '+status);button.setAttribute('aria-pressed',String(n.id===selected));button.removeAttribute('title');
        const count=data.children.get(n.id)?.filter(x=>x.project_id===n.project_id).length||0;let toggle=a.label.querySelector('[data-expand-agent]');
        if(count){if(!toggle){toggle=document.createElement('button');toggle.className='agent-3d-branch';toggle.dataset.expandAgent=n.id;a.label.append(toggle);}toggle.setAttribute('aria-label',(data.collapsed.has(n.id)?ui('展开'):ui('收起'))+' '+count+ui(' 分支'));toggle.setAttribute('aria-expanded',String(!data.collapsed.has(n.id)));toggle.textContent=(data.collapsed.has(n.id)?'+':'−')+count;}else toggle?.remove();
        pose(a,performance.now()/1000,a.group.visible&&motion&&!reduced.matches);
      }
      host.dataset.motion=motion&&!reduced.matches?'live':'paused';const workCount=[...actors.values()].filter(a=>a.activityLive).length;
      updateRoster();
      updateToolStrip();
      const sceneTitle=mode==='prison'?ui('单人隔间'):officeTheme==='night'?ui('暗夜工作室'):ui('现代工作室');
      $('agent-3d-heading').innerHTML='<b>3D / '+sceneTitle+'</b><span>'+actors.size+ui(' 位员工 · ')+rooms.length+ui(' 个项目办公区')+(observation==='live'?' · '+workCount+ui(' 位正在执行'):' · '+(observation==='paused'?ui('观察已暂停'):ui('执行状态待确认')))+ui('</span><div class="agent-3d-link-key"><span><i class="native"></i>主 → Subagent</span><span><i class="business"></i>会话业务委托</span><span><i class="inactive"></i>虚线 · 非执行关系</span></div>');
      emphasize();
      if(first||sceneChanged||data.fit||changed&&!userNavigated)fit();else resize();invalidate();
    }
    function setPanModifier(value){controls.mouseButtons.LEFT=value?T.MOUSE.PAN:T.MOUSE.ROTATE;}
    function setVisible(value){if(value!==visible){if(value)labels.append(detachedLabels);else detachedLabels.append(...labels.childNodes);}visible=value;host.hidden=!value;if(value){syncThemeControls();resize();invalidate();}else{cancelAnimationFrame(raf);raf=0;stopMotion();tooltip.hidden=true;}}
    function debug(){
      const features={};scene.traverse(o=>{if(o.name)features[o.name]=(features[o.name]||0)+1;});
      const cur=committedCamera();
      return {available:true,revision:T.REVISION,mode,officeTheme,visible,ready:host.dataset.ready,selected,hovered,observation,
        motion:motion&&!reduced.matches&&visible&&!document.hidden,features,
        lighting:{background:hex(scene.background.getHex()),ambient:ambient.intensity,sun:sun.intensity,fill:fill.intensity,exposure:renderer.toneMappingExposure,localLights:localLightCount},
        projects:rooms.map(r=>({id:r.id,x:r.x,z:r.z,width:r.width,depth:r.depth,tier:r.tier,teams:r.teams.map(t=>t.main.id)})),
        quality:{pixelRatio:renderer.getPixelRatio(),character:assetState==='ready'?'blender-skinned-glb':'contoured-fallback',assetState,assetStates:{...assetStates},preset:quality,effective:effectiveQuality,contactShadows:ao.enabled,msaa:4,relationships:'bezier'},
        rigs:[...actors.values()].filter(a=>a.avatar).map(a=>({id:a.id,lod:a.avatar.lod,bones:Object.keys(a.avatar.bones).length,species:a.avatar.species})),
        actors:[...actors.values()].map(a=>({id:a.id,status:a.node.status,motion:a.motion,action:a.action,renderMode:!a.inView?'culled':a.overview?'overview':'detail',screenHeight:a.screenHeight,position:a.group.position.toArray(),team:a.p.team,teamColor:hex(teamColor(a.p.team)),appearance:a.appearance,avatarSpecies:a.avatar?.species||'procedural',arm:a.arms[0].rotation.x,joints:{elbow:a.elbows.map(e=>e.rotation.x),wrist:a.wrists.map(w=>w.rotation.x),spine:a.upper.rotation.x,head:a.head.rotation.toArray().slice(0,3)},effects:{visible:a.fx.visible,strength:a.auraMat.uniforms.strength.value,ringScale:a.workRing.scale.x,beacon:a.signal.rotation.y},bubble:{kind:a.label.dataset.bubble,size:a.label.dataset.bubbleSize},detail:{faceVertices:a.face.geometry.attributes.position.count,bodyVertices:a.shirtMesh.geometry.attributes.position.count,visible:a.detailVisible},meshCount:a.group.children.length,cell:Boolean(a.group.getObjectByName('single-cell')),halo:a.halo.visible})),
        edges:edgeObjects.map(e=>({kind:e.kind,state:e.state,downstreamStatus:e.downstreamStatus,active:e.active,visible:e.group.visible,dashed:e.dashed.visible,glowing:e.group.visible&&e.sheen.visible,flow:e.pulse.visible,flowPosition:e.point.position.toArray(),source:e.group.userData.edge.source,target:e.group.userData.edge.target,color:hex(e.color),renderedColor:hex((e.active?e.tubeMat:e.dashMat).color.getHex()),radius:e.radius,apex:e.apex,lane:e.lane,route:'bezier',length:e.length,endpointError:Math.max(e.curve.getPoint(0).distanceTo(actors.get(e.group.userData.edge.source).group.position.clone().add(v(.82,1.12,.84))),e.curve.getPoint(1).distanceTo(actors.get(e.group.userData.edge.target).group.position.clone().add(v(.82,1.12,.84)))),highlighted:e.highlighted,opacity:(e.active?e.tubeMat:e.dashMat).opacity,arrowVisible:e.group.children.find(x=>x.name==='relationship-arrow').visible})),
        cameraPreset,labelMode,linkMode,viewHistory:viewHistory.length,visibleRelationships:edgeObjects.filter(e=>e.group.visible).length,camera:cur.pos.toArray(),target:cur.target.toArray(),render:{calls:renderer.info.render.calls,triangles:renderer.info.render.triangles,frames:renderedFrames,scaleLevel:scaleLevel(),lodPolicy:{...overviewPolicy},inView:inViewCount,crowded:crowdedView,overview:overviewCount,culled:culledCount,details:actors.size-overviewCount-culledCount,labels:[...actors.values()].filter(a=>!a.label.hidden).length,continuous:motion&&observation==='live'&&!reduced.matches&&([...actors.values()].some(a=>a.group.visible&&['working','waiting_agents','waiting_user'].includes(a.node.status))||edgeObjects.some(e=>e.group.visible&&e.active))},memory:{...renderer.info.memory}};
    }
    function screenPoint(id){const a=actors.get(id);if(!a)return null;const p=projection(a.overview?a.group.position.clone().add(v(0,1.58,-.39)):a.head.getWorldPosition(v())),r=host.getBoundingClientRect();return {x:r.x+p.x,y:r.y+p.y,shown:p.shown};}
    function dispose(){
      disposed=true;visible=false;cancelAnimationFrame(raf);cancelPick();resizeObserver.disconnect();reduced.removeEventListener('change',mediaChange);document.removeEventListener('visibilitychange',visibilityChange);controls.dispose();
      for(const a of actors.values())if(a.avatar)for(const m of a.avatar.materials.values())m.dispose();
      for(const a of actors.values())people.add(a.group);
      clearOverview();clearArchitectureBatches();clear(architecture);clear(people);clear(links);for(const m of mats.values()){if(m.userData.ownedMap)m.map.dispose();m.dispose();}for(const t of textures.values())t.dispose();for(const g of geos.values())g.dispose();for(const w of walls)w.m.dispose();
      ao.dispose();renderPass.dispose();outputPass.dispose();composer.dispose();environment.dispose();renderer.dispose();renderer.domElement.remove();
    }
    return {available:true,update,setVisible,setPanModifier,fit:()=>{rememberView();userNavigated=true;fit();},zoom,focus,focusProject,pan,debug,screenPoint,dispose};
  }
  window.CodexAgentScenes={create,metrics:(_mode,kind)=>({width:kind==='subagent'?220:248,height:kind==='subagent'?136:160})};
})();
