import type {Observation} from './api';

const issues:Readonly<Record<string,string>>={
  unreachable:'Could not reach a server on this port.',
  wrong_api:'The server did not return a compatible model list.',
  invalid_response:'The server did not return a compatible model list.',
  no_models:'The server did not list any models.',
  not_listening:'Nothing is listening on this port. Start the server in its original launcher.',
  unidentified_listener:'LMDash could not identify the process on this port and did not contact it.',
  socket_activated:'This port is socket-activated and won’t be contacted.',
  timeout:'The model list check timed out. Verify the server is ready and try again.',
  response_too_large:'The model list was too large to check.',
  port_conflicts_with_config:'This port is reserved by another LMDash setting. Choose the inference server’s port.',
  endpoint_configured_not_checked:'This port was saved but has not been checked in this session.',
};

export function ReportedModels({observation}:{observation:Observation}){
  const {reason,state,verified,model_ids}=observation;
  if(!verified||!model_ids.length){
    // Render a human-readable backend detail if present; otherwise translate known codes.
    const detail=reason&&!/^[a-z][a-z0-9_-]*$/.test(reason)?reason:null;
    return <p>{detail??issues[reason]??issues[state]??'Could not verify a model list. Check that the local server is running and try again.'}</p>;
  }
  return <><p>Models reported by the server:</p><ul className="observed-models">{model_ids.map((id,index)=><li key={index}><code>{id}</code></li>)}</ul><p>LMDash checked the model list. It has not generated a response.</p></>;
}
