import type {SetupStatus} from './api';
import ExactCommand from './ExactCommand';

type InstallKind=SetupStatus['install_kind'];

export default function LocalSetupPlan({installKind,target}:{installKind:InstallKind;target:'engine'|'model-folder'}){
  const cli=installKind==='deb'?'/usr/bin/lmdash':installKind==='bundle'?'~/.local/bin/lmdash':'.venv/bin/python -B -m lmdash';
  const engine=target==='engine';
  const choice=engine?"--llama-binary '/absolute/path/to/llama-server'":"--model-root '/absolute/path/to/model folder'";
  return <div className="local-setup-plan">
    <p>{engine&&'Already built llama.cpp yourself? '}{installKind!=='source'
      ? 'Run these commands from any directory.'
      : 'Open a terminal in the same checkout that’s serving this dashboard.'} Use the same profile environment as the dashboard.</p>
    <p>Replace the example path with the shell-quoted absolute path to {engine?<code>llama-server</code>:'the model folder'}. Review the diff locally. Only if you approve it, replace <code>PLAN_ID</code> with the returned ID and run the apply command.</p>
    <ExactCommand title={engine?'Plan a custom llama.cpp registration':'Plan a model folder'} command={`${cli} setup plan --json --details ${choice}`}/>
    <ExactCommand title="Apply the reviewed plan" command={`${cli} setup apply 'PLAN_ID'`}/>
    {engine&&<p>After applying, choose <strong>Check again</strong>, then select <strong>Check engine compatibility</strong> for the configured engine.</p>}
  </div>;
}

export function ModelFolderPlan({installKind}:{installKind?:InstallKind}){
  return <details className="setup-instructions model-folder-plan">
    <summary>Set a model folder</summary>
    <div className="model-folder-steps">
      <p>Choose one folder you know contains models, not your home directory. For a single GGUF, use <strong>Add GGUF</strong> instead.</p>
      {installKind?<LocalSetupPlan installKind={installKind} target="model-folder"/>
        :<p>See <code>SETUP.md</code> for the terminal commands for your installation. Use <code>setup plan --model-root</code>, review the plan, then apply it locally.</p>}
      <p>After applying, restart only this dashboard instance with the same profile. <strong>Check again</strong> cannot reload the folder. Then select <strong>Scan folder</strong> in the Model library to index it.</p>
    </div>
  </details>;
}