import {useState} from 'react';
import {Check,Copy,Terminal} from 'lucide-react';
import {Alert} from './components';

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
