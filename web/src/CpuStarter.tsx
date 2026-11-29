import type {ReactNode} from 'react';
import ExactCommand from './ExactCommand';

const release='https://github.com/ggml-org/llama.cpp/releases';
const build='b12359';
const archive=`llama-${build}-bin-ubuntu-x64.tar.gz`;
const gguf='qwen2.5-0.5b-instruct-q4_k_m.gguf';
const model='https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF';
const revision='9217f5db79a29953eb74d5343926648285ec7e67';
const engineHash='0bc1f091e8916102b6d8f2cf944233a620e90a0f856c72d0ce41150c65c2e72e';
const modelHash='74a4da8c9fdbcd15bd1f6d01d621410d31c6fc00986f5eb687824e7b93d7a9db';
const verify=(hash:string,file:string)=>`printf '%s  %s\\n' '${hash}' '${file}' | sha256sum --check -`;
const installEngine=`(
set -eu
${verify(engineHash,archive)}
case "\${XDG_DATA_HOME:-}" in
  /*) data="$XDG_DATA_HOME" ;;
  *) data="$HOME/.local/share" ;;
esac
mkdir -p "$data/lmdash/engines"
tar --no-same-owner -xzf '${archive}' -C "$data/lmdash/engines"
)`;
const starterRequest=`curl -q --noproxy '*' --fail --silent --show-error --max-time 30 \\
  'http://127.0.0.1:PORT/v1/chat/completions' \\
  -H 'Content-Type: application/json' \\
  --data-binary '${JSON.stringify({model:gguf.slice(0,-5),messages:[{role:'user',content:'Say hello in one word.'}],max_tokens:16,temperature:0,stream:false})}'`;

export function StarterTest(){
  return <details className="setup-instructions">
    <summary>Try the pinned CPU starter after launch</summary>
    <p>Use this only for the pinned Qwen GGUF with its default CPU starter alias. When your server is ready, replace <code>PORT</code> with the number after <code>--port</code> in the launch command. Running this sends one short request to your model on this computer.</p>
    <ExactCommand title="Test the pinned CPU starter" command={starterRequest}/>
    <p>Look for the answer in <code>choices[0].message.content</code>. A model list or a ready status alone is not a response.</p>
  </details>;
}

function Source({href,children}:{href:string;children:ReactNode}){
  return <a href={href} target="_blank" rel="noopener noreferrer">{children}</a>;
}

export function EngineRecipe(){
  return <>
    <p>For Ubuntu 24.04 on a 64-bit Intel or AMD computer, use the tested CPU build. No GPU driver is needed.</p>
    <p><Source href={`${release}/download/${build}/${archive}`}>Download llama.cpp {build}</Source> (MIT; 23.3 MB download, 58.7 MB unpacked). Install <code>libgomp1</code> with Ubuntu’s package manager if it is missing.</p>
    <details className="setup-instructions">
      <summary>Terminal instructions to check and unpack the download</summary>
      <p>Open a terminal in the folder containing the archive (usually <code>~/Downloads</code>). If <code>libgomp1</code> is missing, run <code>sudo apt install libgomp1</code>, then run the command below. It verifies the download before unpacking the whole build.</p>
      <ExactCommand title="Check and unpack llama.cpp" command={installEngine}/>
      <p>Leave the bundled libraries beside <code>llama-server</code> in <code>~/.local/share/lmdash/engines/llama-b12359/</code> (or under your XDG data folder). Return here and choose <strong>Check again</strong>.</p>
    </details>
    <p>For other builds or platforms, see the <Source href="https://github.com/ggml-org/llama.cpp/blob/master/docs/install.md">official llama.cpp install instructions</Source>.</p>
  </>;
}

export function ModelRecipe(){
  return <>
    <p><Source href={`${model}/resolve/${revision}/${gguf}?download=true`}>Download the starter GGUF</Source> from <Source href={`${model}/tree/${revision}`}>Qwen on Hugging Face</Source>: <code>{gguf}</code> (491,400,032 bytes; Apache-2.0). It’s a single-file model for text chat.</p>
    <p>A short CPU inference test peaked at about 680 MiB and passed with 2 GiB and 4 GiB inference limits, without swap. This is not a whole-system RAM requirement; allow more room for your desktop and other apps.</p>
    <details className="setup-instructions">
      <summary>Check the model download</summary>
      <p>Run this in the folder where you saved the file:</p>
      <ExactCommand title="Check the GGUF download" command={verify(modelHash,gguf)}/>
    </details>
    <p>Save the GGUF in any local folder, then add its path. LMDash leaves the file where it is. For a split model, put every part (shard) in the same folder. A vision projector is an attachment, not the model file.</p>
    <StarterTest/>
    <p>Other models: <Source href="https://huggingface.co/docs/hub/gguf-llamacpp">Hugging Face’s llama.cpp guide</Source>.</p>
  </>;
}
