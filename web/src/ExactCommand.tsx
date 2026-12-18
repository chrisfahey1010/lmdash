import {useState} from 'react';
import {Check,Copy,Terminal} from 'lucide-react';
import {Alert} from './components';

export type LiteralArguments = {argv:string[];working_directory:string};

export function ExactArguments({args,title='Exact launch arguments'}:{args:LiteralArguments;title?:string}){
  const text=JSON.stringify(args.argv,null,2);
  const [result,setResult]=useState<{text:string;ok:boolean}>();
  async function copy(){
    try{await navigator.clipboard.writeText(text);setResult({text,ok:true});}
    catch{setResult({text,ok:false});}
  }
  return <section className="command literal-arguments">
    <div className="command-head"><h3><Terminal/> {title}</h3><button type="button" onClick={()=>void copy()}>{result?.text===text&&result.ok?<><Check/>Copied</>:<><Copy/>Copy arguments</>}</button></div>
    <p>Working directory: <code>{args.working_directory}</code></p>
    <p>Each array element is one argument. This is not a terminal command.</p>
    <pre tabIndex={0}>{text}</pre>
    {result?.text===text&&!result.ok&&<Alert>Clipboard unavailable. Select and copy the arguments above.</Alert>}
  </section>;
}

export default function ExactCommand({command,issue,title='Exact command'}:{command:string;issue?:string;title?:string}){
  const [copied,setCopied]=useState(''),[copyError,setCopyError]=useState('');
  const done=!!command&&copied===command;
  async function copy(){
    try{await navigator.clipboard.writeText(command);setCopied(command);setCopyError('');}
    catch{setCopyError('Clipboard unavailable. Select and copy the command below.');}
  }
  return <section className="command">
    <div className="command-head"><h3><Terminal/> {title}</h3><button disabled={!command} onClick={()=>void copy()}>{done?<Check/>:<Copy/>}{done?'Copied':'Copy command'}</button></div>
    {issue?<Alert>{issue}</Alert>:<pre tabIndex={0}>{command||'Validating configuration…'}</pre>}{copyError&&<Alert>{copyError}</Alert>}
  </section>;
}
