import type {SetupStatus} from './api';
import ExactCommand from './ExactCommand';

export default function LocalSetupPlan({installKind}:{installKind:SetupStatus['install_kind']}){
  const cli=installKind==='bundle'?'~/.local/bin/lmdash':'.venv/bin/python -B -m lmdash';
  return <>
    <p>Already built llama.cpp yourself? {installKind==='bundle'
      ? 'Run these commands from any directory.'
      : 'Open a terminal in the same checkout that’s serving this dashboard.'} Use the same profile environment as the dashboard.</p>
    <p>Replace the example path with your shell-quoted absolute <code>llama-server</code> path. Review the diff locally. Only if you approve it, replace <code>PLAN_ID</code> with the returned ID and run the apply command.</p>
    <ExactCommand title="Plan a custom llama.cpp registration" command={`${cli} setup plan --json --details --llama-binary '/absolute/path/to/llama-server'`}/>
    <ExactCommand title="Apply the reviewed plan" command={`${cli} setup apply 'PLAN_ID'`}/>
    <p>After applying, choose <strong>Check again</strong>, then select the configured engine to check it in this dashboard.</p>
  </>;
}