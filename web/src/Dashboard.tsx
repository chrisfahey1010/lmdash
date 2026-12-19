import {useCallback,useEffect,useLayoutEffect,useRef,useState} from 'react';
import {Activity,ArrowDown,ArrowRight,Box,Check,Folder,MonitorDot,RotateCcw,SlidersHorizontal,Terminal,X} from 'lucide-react';
import {api,placement,catalogEntries,choose,engineIds,engineLabel,errorText,includesTarget,isLlamaModel,remember,remembered,launchSupervisorIssue,modelLaunchIssue,runModeLabel,supervisorIssue,type EngineId,type Library as Catalog,type PreviousRun,type ReviewedStarterLaunch,type Run,type Service,type SetupStatus,type Status,type StrataModel} from './api';
import {useFeed} from './useFeed';
import {Alert,Modal,titleCase} from './components';
import Library from './Library';
import Editor,{NoModel,type LlamaDraft} from './Editor';
import EngineSelector,{SetupLaunch} from './EngineSelector';
import StrataEditor,{type StrataDraft} from './StrataEditor';
import MayaEditor,{type MayaDraft} from './MayaEditor';
import Monitor,{canControlService} from './Monitor';
import Runtime from './Runtime';
import Onboarding,{type SetupDestination} from './Onboarding';
import {isOwnedStarterRun,starterStartIssue} from './CpuStarter';
import OptionalIntegrations,{type IntegrationTarget} from './OptionalIntegrations';
import WorkspaceEngineSetup from './WorkspaceEngineSetup';
import ExistingLlama from './ExistingLlama';
import {ExactArguments} from './ExactCommand';
import {stops,TourContext,TourStop,tourProgress,type WorkspacePane} from './WorkspaceTour';
import {prepareLaunch,recheckWindowsPreview,runtimeIssue,windowsRunKey,workspaceDevices,workspaceEngineKey,WINDOWS_REVIEW_CHANGED,type LaunchRequest,type LaunchTarget} from './launch';
import './engines.css';

type Action={kind:'switch';run:Run;target:LaunchTarget}|{kind:'stop';run:Run}|{kind:'service';service:Service;verb:string}|{kind:'restore';run:Run;previous:PreviousRun};
const RUN_CHANGED='The active run changed. Review the runtime before trying again.';
const LAUNCH_NOTICE='Launch request submitted.';
const SETUP_SKIP='lmdash.setup-skipped.v1';
const TOUR_SEEN='lmdash.tour.v1';
function savedFlag(key:string){try{return localStorage.getItem(key)==='1';}catch{return false;}}
type EngineChoice={engine:EngineId;targets?:Partial<Record<EngineId,string>>};
const tabs=[{id:'library',name:'Library',Icon:Folder},{id:'configure',name:'Configure',Icon:SlidersHorizontal},{id:'monitor',name:'Monitor',Icon:Activity}] as const;
function sameRun(before:Run,now:Run){return before.run_id===now.run_id&&before.managed===now.managed;}
function recoverable(run:Run|null,windows:boolean){
  // Windows only publishes a previous snapshot after the failed Job settles;
  // its failure token remains valid for Restore but does not grant Stop.
  return run?.run_id&&run.state==='failed'&&(windows?!run.managed:run.managed)?run.previous:undefined;
}
function windowsReviewIssue(target:LaunchTarget,status:Status|null,stale:boolean){
  const request=target.request;
  if(!('windowsReview' in request))return '';
  if(stale||!status)return 'Runtime status is unavailable. Review the launch again after a successful status check.';
  if(windowsRunKey(status.run)!==request.windowsReview.runKey)return RUN_CHANGED;
  if(status.capabilities?.platform!=='windows'||request.engine==='llama.cpp'&&workspaceEngineKey(status.workspace,request.options.gpu_layers)!==request.windowsReview.engineKey)return WINDOWS_REVIEW_CHANGED;
  return modelLaunchIssue(status.capabilities);
}
function windowsRestoreIssue(previous:PreviousRun,status:Status){
  if(previous.mode==='cpu'&&status.workspace?.cpu.state!=='verified')return 'Verify the CPU engine before restoring this configuration.';
  if(previous.mode==='vulkan'&&(!workspaceEngineKey(status.workspace,'all')||!previous.device_key||previous.device_key!==status.workspace?.gpu?.selected?.key))
    return 'Verify and select the previous Vulkan device before restoring this configuration.';
  return '';
}
function serviceStatusIssue(status:Status){
  return status.services_status==='busy'?'Integration status is busy. Waiting for the next update.':
    status.services_status==='unavailable'?'Integration status is unavailable.':'';
}
function mergeServiceRows(previous:Status|null,next:Status){
  return serviceStatusIssue(next)?{...next,services:previous?.services??[]}:next;
}
export default function Dashboard(){
  const lib=useFeed<Catalog>('/library'),status=useFeed<Status>('/status',2500,mergeServiceRows);
  const setup=useFeed<SetupStatus>('/setup/status');
  const [showHelp,setShowHelp]=useState(false),[skipped,setSkipped]=useState(()=>savedFlag(SETUP_SKIP));
  const [finding,setFinding]=useState(false);
  const [setupView,setSetupView]=useState<'closed'|'start'|'local'|'library'|'connect'>('closed');
  const [integrationView,setIntegrationView]=useState<{activation:number;target?:IntegrationTarget}|null>(null);
  const [setupFocus,setSetupFocus]=useState<SetupDestination|'help'|'guide'|'integrations'|null>(null);
  const integrationOrigin=useRef<HTMLButtonElement|null>(null);
  const help=useRef<HTMLButtonElement>(null),libraryAdd=useRef<HTMLButtonElement>(null),libraryScan=useRef<HTMLButtonElement>(null),workspace=useRef<HTMLDivElement>(null),cancelStop=useRef<HTMLButtonElement>(null);
  const [last,setLast]=useState<string|null>(remembered),[tab,setTab]=useState<WorkspacePane>('configure');
  const [tour,setTour]=useState<{index:number;returnTo:WorkspacePane}|null>(null);
  const [tourSeen,setTourSeen]=useState(()=>savedFlag(TOUR_SEEN));
  const activeSetup=setupView==='start'||setupView==='local'||setupView==='connect',resumeSetup=setupView==='library';
  const showSetup=activeSetup&&!integrationView&&!tour;
  const [choices,setChoices]=useState<Record<string,EngineChoice>>({});
  const llamaDrafts=useRef(new Map<string,LlamaDraft>());
  const strataDrafts=useRef(new Map<string,StrataDraft>());
  const mayaDrafts=useRef(new Map<string,MayaDraft>());
  const [action,setAction]=useState<Action|null>(null),[busy,setBusy]=useState(false),[message,setMessage]=useState(''),[notice,setNotice]=useState('');const guard=useRef(false);
  const [reviewVersion,setReviewVersion]=useState(0);
  const invalidatedSwitch=useRef<LaunchTarget|null>(null);
  useLayoutEffect(()=>{
    if(!setupFocus||showSetup&&['add','scan','preview'].includes(setupFocus))return;
    const origin=integrationOrigin.current;
    const destination=setupFocus==='help'?help.current:setupFocus==='guide'?document.getElementById('setup-title'):
      setupFocus==='integrations'?(origin?.isConnected&&!origin.matches(':disabled')?origin:document.getElementById('monitor-integration-setup')):
      setupFocus==='add'?libraryAdd.current:setupFocus==='scan'?libraryScan.current:workspace.current?.querySelector<HTMLElement>('.editor[tabindex="-1"]');
    (destination??workspace.current)?.focus();setSetupFocus(null);
  },[showSetup,setupFocus]);
  useLayoutEffect(()=>{
    if(tour)workspace.current?.querySelector<HTMLElement>(stops[tour.index].selector)?.focus();
  },[tour]);
  const setupData=setup.data?.version===1?setup.data:null;
  const capabilities=status.data?.capabilities??setupData?.capabilities;
  // Don't mount Linux-only controls or their feeds before a platform response.
  const platformKnown=!!(status.data||setup.data||status.error&&setup.error);
  const windows=capabilities?.platform==='windows';
  const previewIssue=modelLaunchIssue(capabilities);
  const windowsWorkspace=windows&&!previewIssue;
  const tourMode=windowsWorkspace?'windows-workspace':windows?'windows-preview':'linux';
  const scanAvailable=platformKnown&&capabilities?.scan.available!==false;
  const integrationReason=capabilities?.integrations.detail;
  const showMonitorJournal=platformKnown&&!previewIssue;
  const showRuntime=platformKnown&&(!previewIssue||capabilities?.observe.available!==false||capabilities?.telemetry.available!==false);
  const windowsCpu=windows&&capabilities?.starter.available;
  const invite=!skipped&&(windows||setupData&&!setupData.legacy&&!setupData.observation?.verified
    &&(setupData.engine.state!=='available'||setupData.model.state!=='available'));
  function openSetup(){
    setShowHelp(false);setTour(null);setIntegrationView(null);
    if(activeSetup)setSetupFocus('guide');
    else setSetupView(resumeSetup?'local':'start');
  }
  function openIntegrations(origin:HTMLButtonElement|null,target?:IntegrationTarget){
    if(!platformKnown||integrationReason)return;
    setShowHelp(false);setTour(null);integrationOrigin.current=origin;
    setIntegrationView(current=>({activation:(current?.activation??0)+1,target}));
  }
  function closeIntegrations(){
    if(integrationOrigin.current)setTab('monitor');
    setIntegrationView(null);setSetupFocus(integrationOrigin.current?'integrations':'help');
  }
  function skipSetup(){
    try{localStorage.setItem(SETUP_SKIP,'1');}catch{/* skip still works for this visit */}
    setSetupFocus('help');setSkipped(true);setSetupView('closed');
  }
  function replayTour(){
    setShowHelp(false);setIntegrationView(null);setTab('library');
    setTour({index:0,returnTo:tour?.returnTo??tab});
  }
  function goTour(index:number){
    if(!tour)return;
    setTab(stops[index].pane);setTour({...tour,index});
  }
  function closeTour(){
    if(!tour)return;
    try{localStorage.setItem(TOUR_SEEN,'1');}catch{/* the invitation stays dismissed for this visit */}
    setTourSeen(true);
    setTab(tour.returnTo);setTour(null);setSetupFocus('help');
  }
  useEffect(()=>{
    if(notice!==LAUNCH_NOTICE)return;
    const timer=setTimeout(()=>setNotice(current=>current===LAUNCH_NOTICE?'':current),5000);
    return()=>clearTimeout(timer);
  },[notice]);
  const run=status.data?.run??null;
  const observedPort=status.data?.observation?.port;
  const controlIssue=previewIssue||launchSupervisorIssue(status.data?.supervisor);
  const sources=lib.data?.models??[],entries=catalogEntries(lib.data);
  const defaultSource=choose(sources,null);
  const entry=entries.find(e=>e.id===last||includesTarget(e,last))??entries.find(e=>includesTarget(e,defaultSource));
  const preference=entry?choices[entry.id]:undefined;
  const runtimeSource=run?.managed?run.configuration?.model_id:undefined;
  const selectedSource=sources.find(m=>m.id===last&&entry&&includesTarget(entry,last))
    ??sources.find(m=>m.id===runtimeSource&&entry&&includesTarget(entry,runtimeSource));
  const selectedEngine=selectedSource?.engine??'llama.cpp';
  const lookup=(id:EngineId)=>lib.data?.engines?.[id]??(id==='llama.cpp'?lib.data?.engine:undefined);
  const availableTarget=(id:EngineId)=>!!entry?.targets[id]?.some(target=>sources.some(source=>source.id===target&&source.available));
  const choicesHere=engineIds.filter(id=>!windows||!!lookup(id));
  const engineId=(preference?.engine&&choicesHere.includes(preference.engine)?preference.engine:undefined)
    ??(selectedSource&&choicesHere.includes(selectedEngine)&&!entry?.incompatible?.[selectedEngine]?selectedEngine:undefined)
    ??choicesHere.find(id=>!entry?.incompatible?.[id]&&lookup(id)?.available&&availableTarget(id))
    ??choicesHere.find(id=>!entry?.incompatible?.[id]&&entry?.targets[id]?.length)??'llama.cpp';
  const engine=lookup(engineId);
  const workspaceStatus=status.data?.workspace;
  const verifiedEngines=windowsWorkspace?[
    workspaceStatus?.cpu.state==='verified'?'CPU':null, workspaceEngineKey(workspaceStatus,'all')?'Vulkan':null,
  ].filter(Boolean):[];
  const engineSummary=windowsWorkspace&&engineId==='llama.cpp'?(verifiedEngines.length?`${verifiedEngines.join(' + ')} verified`:'Engine setup required'):
    engine?.available?engine.version||'Version unreported':'Engine unavailable';
  const targets=entry?.targets[engineId]??[];
  const target=preference?.targets?.[engineId]
    ??(selectedSource&&targets.includes(selectedSource.id)?selectedSource.id:undefined)
    ??targets.find(id=>sources.some(m=>m.id===id&&m.available))??targets[0];
  // A remembered profile can move to another checkpoint on re-verification.
  const model=entry?.incompatible?.[engineId]||!target||!targets.includes(target)?undefined:sources.find(m=>m.id===target);
  useLayoutEffect(()=>{
    if(action?.kind!=='switch'||!('windowsReview' in action.target.request))return;
    const issue=windowsReviewIssue(action.target,status.data,!!status.error)||
      (lib.error||!model?.available||model.id!==action.target.request.model_id||(!isLlamaModel(model)&&model.revision!==action.target.request.windowsReview.engineKey)?WINDOWS_REVIEW_CHANGED:'');
    if(!issue)return;
    invalidatedSwitch.current=action.target;
    if(!busy){setAction(null);setMessage(issue);setReviewVersion(v=>v+1);}
  },[action,busy,status.data,status.error,lib.error,model]);
  const waitingForEditor=!entry||!(status.data||status.error);
  const profiles=sources.filter((m):m is StrataModel=>m.engine==='strata'&&!!entry?.targets.strata?.includes(m.id));
  async function withLock(fn:()=>Promise<void>){if(guard.current)return;guard.current=true;setBusy(true);setMessage('');setNotice('');try{await fn();}finally{guard.current=false;setBusy(false);}}
  async function act(fn:()=>Promise<void>){await withLock(async()=>{try{await fn();}catch(e){setMessage(errorText(e));setAction(null);try{await status.refresh();}catch{/* error in status strip */}}});}
  const chooseModel=(id:string)=>{if(guard.current||action)return;setLast(id);remember(id);setTour(null);setTab('configure');setMessage('');setNotice('');};
  function forgetRemoved(entryId:string,modelIds:string[]){
    for(const id of modelIds)llamaDrafts.current.delete(id);
    setChoices(current=>{
      const previous=current[entryId];
      if(!previous)return current;
      const next={...current};
      if(previous.engine==='llama.cpp')delete next[entryId];
      else next[entryId]={...previous,targets:{...previous.targets,'llama.cpp':undefined}};
      return next;
    });
    if(last&&modelIds.includes(last)){setLast(entryId);remember(entryId);}
  }
  const chooseEngine=(id:EngineId,profile?:string)=>{
    if(!entry||guard.current||action||entry.incompatible?.[id])return;
    setChoices(current=>({...current,[entry.id]:{engine:id,targets:{...current[entry.id]?.targets,...(profile?{[id]:profile}:{})}}}));
    setMessage('');setNotice('');
  };
  async function checkedRun(old:Run,target:LaunchTarget){
    const request=target.request, reviewed='windowsReview' in request;
    const fresh=await (reviewed?status.refreshCurrent():status.refresh());
    const {run:current,supervisor,observation,capabilities}=fresh;
    if(!sameRun(old,current))throw new Error(RUN_CHANGED);
    if(reviewed){
      if(current.managed&&current.starter)throw new Error('Stop the guided CPU starter before launching a workspace model.');
      const issue=windowsReviewIssue(target,fresh,false);
      if(issue||invalidatedSwitch.current===target)throw new Error(issue||WINDOWS_REVIEW_CHANGED);
    }
    const block=modelLaunchIssue(capabilities)||launchSupervisorIssue(supervisor)||runtimeIssue(current,target.port,target.request.engine,observation?.port,reviewed);
    if(block)throw new Error(block);
    return current;
  }
  async function launch(target:LaunchTarget,old:Run){
    if('windowsReview' in target.request)await recheckWindowsPreview(target.request);
    const current=await checkedRun(old,target);
    const {model_id,engine,options,preset_id}=target.request;
    const reviewed='windowsReview' in target.request?{review_id:target.request.windowsReview.preview.review_id}:{};
    await api('/launch',{model_id,engine,options,preset_id,...reviewed,expected_run_id:current.managed?current.run_id:null});
    setAction(null);await status.refresh();setNotice(LAUNCH_NOTICE);
  }
  function beginLaunch(request:LaunchRequest){
    if(!run||status.error||controlIssue)return;
    void act(async()=>{
      try{
        const target=await prepareLaunch(request);
        if('windowsReview' in request&&!run.managed){await launch(target,run);return;}
        const current=await checkedRun(run,target);
        if(current.managed){
          if('windowsReview' in request)await recheckWindowsPreview(request);
          setAction({kind:'switch',run:current,target});
        }else await launch(target,current);
      }catch(e){if('windowsReview' in request)setReviewVersion(v=>v+1);throw e;}
    });
  }
  const connected=!!status.data&&!status.error;const locked=busy||!!action;
  const findEngine=setupData&&!setupData.config_read_only&&!previewIssue&&!setup.error&&!locked?()=>setFinding(true):undefined;
  const integrationIssue=status.error?'Integration status is unavailable.':status.data?serviceStatusIssue(status.data):'';
  const setupTarget=sources.filter(isLlamaModel).filter(source=>source.available).map(source=>({source,entry:entries.find(e=>e.targets['llama.cpp']?.includes(source.id)&&!e.incompatible?.['llama.cpp'])}));
  const setupModel=setupTarget.find(item=>item.entry&&item.source.id===model?.id)??setupTarget.find(item=>item.entry);
  const canSetupPreview=!!setupModel&&(windowsWorkspace||!!lookup('llama.cpp')?.available)&&connected&&!lib.error&&!controlIssue;
  function jumpFromSetup(destination:SetupDestination){
    if(locked||destination==='scan'&&!scanAvailable)return;
    if(destination==='preview'){
      if(!canSetupPreview||!setupModel?.entry)return;
      const {source,entry:checkpoint}=setupModel;
      setChoices(current=>({...current,[checkpoint.id]:{engine:'llama.cpp',targets:{...current[checkpoint.id]?.targets,'llama.cpp':source.id}}}));
      chooseModel(source.id);
    }else setTab('library');
    setSetupView(destination==='preview'?'closed':'library');setSetupFocus(destination);
  }
  const refreshWorkspace=()=>Promise.all([lib.refresh(),status.refresh()]);
  const refreshWorkspaceSetup=useCallback(()=>Promise.all([setup.refresh(),lib.refresh(),status.refresh()]),[setup.refresh,lib.refresh,status.refresh]);
  async function changeWorkspaceEngine(path:string,body:object){
    if(guard.current||action||status.error)throw new Error('Wait for a fresh status check before changing the engine.');
    let result:SetupStatus|undefined;
    await withLock(async()=>{
      if('device_id' in body){
        const gpu=(await status.refreshCurrent()).workspace?.gpu;
        if(!workspaceDevices(gpu).some(device=>device.id===body.device_id))
          throw new Error('The Vulkan device list changed. Verify the GPU engine and choose again.');
      }
      setReviewVersion(v=>v+1);
      result=await setup.load(path,body);
      await refreshWorkspace();
    });
    if(!result)throw new Error('Another dashboard action is in progress.');
    return result;
  }
  async function refreshObservation(){
    const [settings,current]=await Promise.all([setup.refreshCurrent(),status.refreshCurrent()]);
    if(windows&&settings.observation?.port!==current.observation?.port)throw new Error('Could not verify the saved connection.');
    return settings.observation?.port;
  }
  async function refreshIntegrations(){
    const refreshed=await status.refreshCurrent();
    const issue=serviceStatusIssue(refreshed);
    if(issue)throw new Error(issue);
    if(windows)void setup.refresh().catch(()=>{});
    return refreshed.services;
  }
  async function checkSetup(){
    await setup.load('/setup/recheck',{});
    await refreshWorkspace();
  }
  async function useSetupEngine(candidate_id:string){
    const result=await setup.load('/setup/engine',{candidate_id});
    if(result.engine.state==='available')await refreshWorkspace();
    return result;
  }
  async function prepareStarter(asset:'engine'|'model'){
    if(action)return;
    await withLock(async()=>{
      const {starter,engine:engineCheck}=await setup.load(`/setup/starter/${asset}`,{});
      if(asset==='engine'&&engineCheck.reason==='starter_verification_timed_out')
        throw new Error('Starter engine verification timed out. Choose Verify / Use starter engine to try again.');
      await refreshWorkspace();
      if(asset==='engine'&&!starter?.engine_verified)throw new Error('LMDash could not verify the starter engine. Check setup and try again.');
      if(asset==='model'&&!starter?.model_id)throw new Error('LMDash could not add the starter model. Check setup and try again.');
    });
  }
  async function startStarter(request:ReviewedStarterLaunch){
    if(action)return;
    await withLock(async()=>{
      const current=(await setup.refreshCurrent()).starter?.launch;
      if(current?.model_id!==request.model_id)throw new Error('Starter setup changed. Review the command again before starting.');
      const issue=starterStartIssue(await status.refreshCurrent(),request.starter_port);
      if(issue)throw new Error(issue);
      await api('/launch',request);
      await status.refresh();
    });
  }
  async function testStarter(expected_run_id:string,expected_invocation_id:string){
    if(action||guard.current)throw new Error('Another dashboard action is in progress.');
    let response='';
    await withLock(async()=>{
      const current=await status.refreshCurrent();
      const issue=supervisorIssue(current.supervisor);
      if(issue)throw new Error(issue);
      if(!isOwnedStarterRun(current.run)||current.run.run_id!==expected_run_id||current.run.starter_invocation!==expected_invocation_id||current.run.state!=='ready')throw new Error(RUN_CHANGED);
      const tested=await api<{response:string}>('/setup/starter/test',{expected_run_id,expected_invocation_id});
      if(!tested?.response?.trim())throw new Error('The starter did not return a model response.');
      response=tested.response;
      try{await status.refresh();}catch{/* Keep the completion for this run; it is hidden until the same run is observed. */}
    });
    return response;
  }
  function stopStarter(expectedId:string){
    if(!guard.current&&!action&&!status.error&&isOwnedStarterRun(run)&&run.run_id===expectedId)setAction({kind:'stop',run});
  }
  // The guided starter has its own opt-in preview, not the draft editor's automatic one.
  const guidedStarter=activeSetup&&!!setupData?.starter?.model_id&&setupData.starter.model_id===model?.id;
  const verifyStrata=windowsWorkspace&&lookup('strata')?.can_verify?()=>void act(async()=>{
    setReviewVersion(v=>v+1);
    try{await setup.load('/setup/workspace/strata/verify',{});}finally{await lib.refresh();}
  }):undefined;
  const engineChoice=entry&&<EngineSelector verifyStrata={verifyStrata} entry={entry} engine={engineId} profiles={profiles} target={target} locked={locked} engines={choicesHere} onEngine={chooseEngine} onProfile={id=>chooseEngine('strata',id)}/>;
  const previous=connected&&!controlIssue?recoverable(run,windows):undefined;
  const restoreIssue=windows&&previous&&status.data?windowsRestoreIssue(previous,status.data):'';
  const switchRequest=action?.kind==='switch'&&'windowsReview' in action.target.request?action.target.request:null;
  function confirm(){
    if(!action)return;
    const a=action;
    const starterStop=a.kind==='stop'&&a.run.starter===true;
    if(a.kind==='service'?integrationIssue||integrationReason:previewIssue&&!(starterStop&&windowsCpu))return;
    void act(async()=>{
      if(a.kind==='switch'){
        const target=a.target.request.engine!=='llama.cpp'?await prepareLaunch(a.target.request):a.target;
        try{await launch(target,a.run);}catch(e){if('windowsReview' in target.request)setReviewVersion(v=>v+1);throw e;}return;
      }
      const s=await (a.kind==='service'||starterStop||windows?status.refreshCurrent():status.refresh());
      const unavailable=a.kind==='service'?s.capabilities?.integrations.detail:
        starterStop?s.capabilities?.starter.detail:modelLaunchIssue(s.capabilities);
      if(unavailable)throw new Error(unavailable);
      let notice:string;
      if(a.kind==='restore'){
        const issue=launchSupervisorIssue(s.supervisor);
        if(issue)throw new Error(issue);
        const saved=recoverable(s.run,windows);
        if(!sameRun(a.run,s.run)||!saved||saved.name!==a.previous.name||saved.port!==a.previous.port||saved.engine!==a.previous.engine||saved.mode!==a.previous.mode||saved.device_key!==a.previous.device_key||saved.device!==a.previous.device||saved.gpu_layers!==a.previous.gpu_layers)throw new Error(RUN_CHANGED);
        if(windows){
          const problem=windowsRestoreIssue(saved,s);
          if(problem)throw new Error(problem);
        }
        await api('/restore',{expected_run_id:a.run.run_id});
        notice='Restore request submitted.';
      }else if(a.kind==='stop'){
        if(!sameRun(a.run,s.run)||!s.run.managed||!s.run.run_id||['unknown','external'].includes(s.run.state)||starterStop&&!isOwnedStarterRun(s.run))throw new Error(RUN_CHANGED);
        await api('/stop',{expected_run_id:a.run.run_id});notice='Stop request submitted.';
      }else{
        const snapshot=a.service,now=s.services.find(v=>v.id===snapshot.id);
        if(serviceStatusIssue(s)||!now||!canControlService(now,a.verb)||now.mode!==snapshot.mode||now.port!==snapshot.port||now.action_token!==snapshot.action_token)
          throw new Error('Service actions changed. Review the current service status.');
        const body=snapshot.mode==='managed'?{expected_action_token:snapshot.action_token}:{};
        await api(`/services/${encodeURIComponent(now.id)}/${encodeURIComponent(a.verb)}`,body);
        notice=`${titleCase(a.verb)} requested for ${a.service.name}.`;
      }
      setAction(null);await status.refresh();setNotice(notice);
      if(starterStop&&showSetup)setSetupFocus('guide');
    });
  }
  return <div className={showSetup||integrationView?'app setup-open':'app'}><a className="skip" href="#workspace">Skip to workspace</a><header className="masthead"><div className="brand"><img src="/mark.svg" alt=""/><h1>LMDash</h1><span className="brand-divider"/><span className="brand-descriptor">Inference console</span></div><div className="dashboard-tools"><span className={'connection '+(connected?'connected':'')}><i/>{connected?'Connected':status.error?'Disconnected':'Connecting'}</span><div className="dashboard-help" onKeyDown={e=>{if(e.key==='Escape'&&showHelp){setShowHelp(false);help.current?.focus();}}}><button ref={help} aria-expanded={showHelp} aria-controls="dashboard-help-options" onClick={()=>setShowHelp(v=>!v)}>Help</button><div id="dashboard-help-options" className="dashboard-help-options" hidden={!showHelp}>
    <button aria-expanded={showSetup} onClick={openSetup}>Setup</button>{platformKnown&&!integrationReason&&<button aria-expanded={!!integrationView} onClick={()=>openIntegrations(null)}>Optional integrations</button>}{platformKnown&&<button onClick={replayTour}>Replay tour</button>}
    </div></div></div></header><main>
    {activeSetup&&<div hidden={!showSetup}><Onboarding key={setupView} startConnect={setupView==='connect'} findEngine={findEngine} startLocal={setupView==='local'} data={setupData} error={setup.error?`Could not check setup: ${setup.error}`:setup.data&&!setupData?'This version of the dashboard cannot read the setup status.':''} canScan={scanAvailable&&!!lib.data?.root} needsModelFolder={scanAvailable&&lib.data?.root===null&&!lib.error} canPreview={canSetupPreview} locked={locked} waitingPlatform={!platformKnown} previewIssue={previewIssue}
      visible={showSetup} refreshSetup={setup.refresh} onPrepareStarter={prepareStarter} runtime={status.error?null:status.data} onStartStarter={startStarter} onTestStarter={testStarter} onStopStarter={stopStarter} onCheck={checkSetup} onUseEngine={useSetupEngine} onJump={jumpFromSetup} refreshObservation={refreshObservation} onSkip={skipSetup}/></div>}
    {integrationView&&!integrationReason?<OptionalIntegrations windows={windows} key={integrationView.activation} target={integrationView.target} services={status.data?.services??[]} statusIssue={integrationIssue||(!status.data?'Waiting for service status…':'')} refreshStatus={refreshIntegrations} onClose={closeIntegrations}/>
      :!activeSetup&&(resumeSetup?!tour:invite)&&<div className={`setup-panel setup-invite${resumeSetup?' setup-resume':''}`}><p>{resumeSetup?'Return to the local model guide.':windowsWorkspace?'Add your own GGUF or try the guided CPU starter in Setup.':windowsCpu?'Download and try a small local model on your CPU.':windows?'Add a local GGUF and save a preset in the Windows preview.':'Set up a local model or connect a server you already run.'}</p><button className="primary" onClick={openSetup}>{resumeSetup?'Resume setup':'Get started'}</button>{!resumeSetup&&findEngine&&setupData?.engine?.state!=='available'&&<button onClick={findEngine}>Use existing llama.cpp</button>}{!resumeSetup&&!tourSeen&&!tour&&<button onClick={replayTour}>Take a tour</button>}</div>}
    {(windowsCpu&&isOwnedStarterRun(run)?!showSetup:showRuntime)&&<Runtime status={status.data} stale={!!status.error} busy={locked} onStop={()=>{if(run&&(!previewIssue||windowsCpu&&isOwnedStarterRun(run)))setAction({kind:'stop',run});}}/>}
    {(message||notice||status.error||previous)&&<div className="notifications">{status.error&&<Alert>Runtime status: {status.error}</Alert>}{message&&<Alert>{message}<button className="inline-close" aria-label="Dismiss error" onClick={()=>setMessage('')}><X/></button></Alert>}{notice&&<div role="status" className="notice"><Check/>{notice}<button className="inline-close" aria-label="Dismiss notification" onClick={()=>setNotice('')}><X/></button></div>}{run&&previous&&<div className="notice recovery"><span>Previous configuration: <strong>{previous.name}</strong>{restoreIssue&&` · ${restoreIssue}`}</span><button disabled={locked||!!restoreIssue} onClick={()=>setAction({kind:'restore',run,previous})}><RotateCcw/> Restore previous configuration</button></div>}</div>}
    <p className="tour-progress" role="status" aria-label="Tour progress" aria-atomic="true">{tour?tourProgress(tour.index,tourMode):''}</p>
    <nav className="pane-nav" aria-label="Workspace panels">{tabs.map(({id,name,Icon})=><button key={id} aria-pressed={tab===id} onClick={()=>{setTour(null);setTab(id);}}><Icon/>{name}</button>)}</nav>
    <TourContext.Provider value={tour?{index:tour.index,mode:tourMode,go:goTour,close:closeTour}:null}>
    <div className="workspace" ref={workspace} id="workspace" tabIndex={-1} data-panel={tab}>
      <Library data={lib.data} entries={entries} error={lib.error} refresh={lib.refresh} selected={entry?.id} onSelect={chooseModel} onAdded={id=>{chooseModel(id);setSetupFocus('preview');}} onRemoved={forgetRemoved} locked={locked} addButton={libraryAdd} scanButton={libraryScan} scanAvailable={scanAvailable} windows={windows} installKind={setup.error?undefined:setupData?.install_kind} onCatalogChange={()=>{void setup.refresh().catch(()=>{});}}/>
      <section className={`panel editor${waitingForEditor?' no-model':''}`} aria-label="Launch configuration" tabIndex={-1}>
        {waitingForEditor?<><Box/><h2>{lib.data&&!entry?'No model selected':'Waiting for the library'}</h2></>:
          <div className="panel-top editor-head"><div><p className="kicker"><SlidersHorizontal/> Configuration</p><h2>Launch workspace</h2></div><span className="engine-tag">{engineLabel[engineId]}</span></div>}
        <TourStop pane="configure"/>
        {!waitingForEditor&&isLlamaModel(model)&&engine&&(guidedStarter&&!windows?<p className="tour-stop">Review the CPU starter in Setup, or choose Preview &amp; launch there to open this workspace with editable settings.</p>:<Editor findEngine={findEngine} key={model.id} model={model} modelName={entry.name} engine={engine} run={status.error||previewIssue?null:run} observedPort={observedPort} libraryError={lib.error} refreshModel={async()=>{await api(`/library/${encodeURIComponent(model.id)}/refresh`,{});await lib.refresh();if(windows)setReviewVersion(v=>v+1);}} onLaunch={beginLaunch} locked={locked} controlIssue={controlIssue} previewIssue={previewIssue} engineChoice={engineChoice} rememberedDraft={llamaDrafts.current.get(model.id)} onDraft={draft=>llamaDrafts.current.set(model.id,draft)} windows={windowsWorkspace?{workspace:status.data?.workspace,reviewVersion,setup:(layers,choice,setChoice)=><WorkspaceEngineSetup recoveryKey={!status.error&&run&&!run.managed&&['idle','failed'].includes(run.state)?`${run.state}:${run.run_id}`:null} choice={choice} setChoice={setChoice} key={placement(layers)==='cpu'?'cpu':'vulkan'} layers={layers} workspace={status.data?.workspace??setupData?.workspace} locked={locked||!!status.error} refresh={refreshWorkspaceSetup} change={changeWorkspaceEngine}/>}:undefined}/>)}
        {!waitingForEditor&&model?.engine==='strata'&&<StrataEditor windowsReviewVersion={windows?reviewVersion:undefined} key={model.id} model={model} modelName={entry.name} engine={engine} libraryError={lib.error} run={status.error?null:run} observedPort={observedPort} locked={locked} controlIssue={controlIssue} onLaunch={beginLaunch} engineChoice={engineChoice} rememberedDraft={strataDrafts.current.get(model.id)} onDraft={draft=>strataDrafts.current.set(model.id,draft)}/>}
        {!waitingForEditor&&model?.engine==='maya'&&<MayaEditor windowsReviewVersion={windows?reviewVersion:undefined} key={model.id} model={model} modelName={entry.name} engine={engine} libraryError={lib.error} run={status.error?null:run} observedPort={observedPort} locked={locked} controlIssue={controlIssue} onLaunch={beginLaunch} engineChoice={engineChoice} rememberedDraft={mayaDrafts.current.get(model.id)} onDraft={draft=>mayaDrafts.current.set(model.id,draft)}/>}
        {!waitingForEditor&&!model&&<SetupLaunch windows={windows} key={`${entry.id}:${engineId}`} entry={entry} engine={engineId} status={engine} choice={engineChoice} run={run} locked={locked} refresh={lib.refresh}/>}
        {waitingForEditor&&(windows?<><p>Add a local GGUF to save a preset. {previewIssue}</p>{verifyStrata&&<button disabled={locked} onClick={verifyStrata}>Verify Strata</button>}</>:<NoModel loaded={!!lib.data&&!entry} canScan={!!lib.data?.root} strata={!!lib.data?.engines?.strata} openLibrary={lib.data?.engines?.strata||lib.data?.engines?.maya?()=>{setTour(null);setTab('library');}:undefined}/>)}
      </section>
      <Monitor services={status.data?.services} run={run} statusIssue={integrationIssue} locked={locked} waitingPlatform={!platformKnown} previewReason={integrationReason??undefined} showJournal={showMonitorJournal} onService={(service,verb)=>setAction({kind:'service',service,verb})} onSetup={openIntegrations}/>
    </div></TourContext.Provider></main>
    {finding&&<ExistingLlama windows={windows} workspace={workspaceStatus??setupData?.workspace} change={changeWorkspaceEngine} onClose={()=>setFinding(false)}
      onConnect={capabilities?.observe.available!==false?()=>{setFinding(false);setTour(null);setIntegrationView(null);setSetupView('connect');}:undefined}
      onNext={()=>{setFinding(false);jumpFromSetup(setupModel?'preview':'add');}} next={setupModel?(canSetupPreview?'Open Launch workspace':null):'Add GGUF'}/>}
    <footer className="app-foot"><span><Terminal/> {engineLabel[engineId]} <em>/</em> {engineSummary}</span><span><MonitorDot/> Local workspace</span></footer>
    {action&&<Modal overline={action.kind==='service'?'Integration':'Managed runtime'} title={action.kind==='switch'?'Switch running model?':action.kind==='stop'?'Stop managed model?':action.kind==='restore'?'Restore previous configuration?':`${titleCase(action.verb)} ${action.service.name}?`} initialFocus={action.kind==='stop'&&action.run.starter?cancelStop:undefined} onClose={()=>{if(!busy)setAction(null);}}><div className="dialog-body">
      {action.kind==='switch'?<><p>The current managed run will stop before the selected configuration launches.</p><div className="transition"><div><span className="kicker">Running now</span><strong>{action.run.name||action.run.run_id}</strong>{action.run.engine&&<small>{engineLabel[action.run.engine]}</small>}{action.run.mode&&<small>{runModeLabel(action.run.mode)}{action.run.device&&` · ${action.run.device}`}</small>}</div><ArrowDown/><div><span className="kicker">Replacement</span><strong>{action.target.request.name}</strong><small>Served as {action.target.servedAs}</small><small>{engineLabel[action.target.request.engine]} · 127.0.0.1:{action.target.port}</small>{switchRequest&&<small>Launch preset: {switchRequest.windowsReview.presetName||'Unsaved configuration'}</small>}{switchRequest?.engine==='llama.cpp'&&<small>{runModeLabel(placement(switchRequest.options.gpu_layers)==='cpu'?'cpu':'vulkan')}{placement(switchRequest.options.gpu_layers)==='custom'&&` · ${switchRequest.options.gpu_layers} layers`}</small>}</div></div>{switchRequest&&<ExactArguments args={switchRequest.windowsReview.preview}/>}</>
      :action.kind==='restore'?<><p>Launch the last configuration in place of the failed run. This does not change any saved presets.</p><div className="transition"><div><span className="kicker">Failed run</span><strong>{action.run.name||action.run.run_id}</strong></div><ArrowDown/><div><span className="kicker">Restore</span><strong>{action.previous.name}</strong>{action.previous.engine&&<small>{engineLabel[action.previous.engine]}</small>}{action.previous.mode&&<small>{runModeLabel(action.previous.mode)}{action.previous.device&&` · ${action.previous.device}`}{action.previous.gpu_layers&&` · ${action.previous.gpu_layers} layers`}</small>}<small>127.0.0.1:{action.previous.port}</small></div></div></>
      :action.kind==='stop'?<p>This stops <strong>{action.run.name||action.run.run_id}</strong> and interrupts active requests. No other service will be changed.</p>:<p>Send a <strong>{action.verb}</strong> request to the local <strong>{action.service.name}</strong> integration. No model settings will change.</p>}
      {action.kind==='service'&&windows&&action.service.mode==='managed'&&<p>Locally authorized portable installation · <code>127.0.0.1:{action.service.port}</code>. Quit LMDash stops this Job. Closing the tab does not.</p>}
      {action.kind==='service'&&integrationIssue&&<p role="status">{integrationIssue}</p>}
      <div className="dialog-actions"><button ref={cancelStop} autoFocus disabled={busy} onClick={()=>setAction(null)}>Cancel</button><button className={action.kind==='stop'||action.kind==='service'&&action.verb==='stop'?'destructive':'primary'} disabled={busy||action.kind==='service'&&!!integrationIssue} onClick={confirm}>Confirm {action.kind==='service'?action.verb:action.kind}<ArrowRight/></button></div></div></Modal>}</div>;
}
