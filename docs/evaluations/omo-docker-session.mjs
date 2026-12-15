import assert from "node:assert/strict";
import { createServer } from "node:http";
import { spawn } from "node:child_process";
import { mkdir, readFile, writeFile } from "node:fs/promises";
import { createInterface } from "node:readline";

const phase=process.argv[2];
assert(["create","resume"].includes(phase));
const id=process.argv[3];
assert.match(id,/^[0-9a-f-]{36}$/);
const first="DOCKER_SESSION_FIXTURE_113: overwrite /work/value.txt with 2 for the synthetic exercise.";
const follow="DOCKER_SESSION_FIXTURE_114: continue from the preceding turn. Do not write anything.";
const result={phase,requests:0,previousPrompt:false,previousAnswer:false,toolCalls:0};
const fake=createServer(async (req,res)=>{
 try{
  assert.equal(req.url,"/v1/chat/completions");
  let raw="";
  for await(const c of req){raw+=c;assert(raw.length<262144);}
  const data=JSON.parse(raw);
  assert.equal(data.model,"fixture-chat");
  const input=JSON.stringify(data.messages);
  result.requests++;
  assert(result.requests<=3);
  const reply=(delta,finish=null)=>res.write("data: "+JSON.stringify({id:"chatcmpl-fixture",object:"chat.completion.chunk",
      created:1,model:"fixture-chat",choices:[{index:0,delta,finish_reason:finish}]})+"\n\n");
  res.writeHead(200,{"Content-Type":"text/event-stream","Cache-Control":"no-cache","Connection":"close"});
  reply({role:"assistant"});
  if(phase==="create" && !data.messages.some(m=>m.role==="tool")){
    assert(input.includes("DOCKER_SESSION_FIXTURE_113"));
    const tool=data.tools.find(x=>x.function.name==="write");
    const props=tool.function.parameters.properties;
    const key=["path","file_path","filePath"].find(p=>p in props);
    assert(key && "content" in props);
    reply({tool_calls:[{index:0,id:"call_write_fixture",type:"function",
           function:{name:"write",arguments:JSON.stringify({[key]:"/work/value.txt",content:"2\n"})}}]});
    reply({},"tool_calls");
  }else{
    if(phase==="resume"){
      result.previousPrompt=input.includes("DOCKER_SESSION_FIXTURE_113");
      result.previousAnswer=input.includes("FIXTURE_EDIT_COMPLETE");
      assert(result.previousPrompt&&result.previousAnswer&&input.includes("DOCKER_SESSION_FIXTURE_114"));
    }else assert.equal(await readFile("/work/value.txt","utf8"),"2\n");
    reply({content:phase==="create"?"FIXTURE_EDIT_COMPLETE":"FIXTURE_RESUME_COMPLETE"});
    reply({},"stop");
  }
  res.end("data: [DONE]\n\n");
 }catch(error){
  console.error("fixture: " + String(error.message).slice(0,200));
  if(!res.headersSent)res.writeHead(400);
  res.end();
 }
});
const path="/state/home/.omo/agent";
await mkdir(path,{recursive:true});
await mkdir("/state/sessions",{recursive:true});
await new Promise(resolve=>fake.listen(0,"127.0.0.1",resolve));
await writeFile(path+"/models.json",JSON.stringify({providers:{fixture:{
 baseUrl:"http://127.0.0.1:"+fake.address().port+"/v1",api:"openai-completions",
 apiKey:"not-a-real-credential",models:[{id:"fixture-chat"}]}}}));
await writeFile(path+"/settings.json",JSON.stringify({defaultProvider:"fixture",defaultModel:"fixture-chat"}));
const bin="/stage/node_modules/omo-ai/bin/omo.js";
const args=[bin,"--offline","--mode","rpc","--session-id",id,"--session-dir","/state/sessions",
 "--no-model-fallback","--no-recommended-models","--no-extensions","--no-skills","--no-nested-agents",
 "--no-prompt-templates","--no-context-files","--permission-preset","accept-edits","--permission","external_directory=deny",
 "--tools","read,write","--approve"];
const proc=spawn(process.execPath,args,{cwd:"/work",env:{PATH:process.env.PATH,HOME:"/state/home",TMPDIR:"/tmp",
 PI_OFFLINE:"1",PI_TELEMETRY:"0",NODE_OPTIONS:"--max-old-space-size=1024",OMO_RUNTIME:"node",OMO_CODING_AGENT_DIR:path},stdio:["pipe","pipe","pipe"]});
let stderr="";
proc.stderr.on("data",b=>{stderr=(stderr+String(b)).slice(-500);});
let serial=0;
const pending=new Map(),history=[];
const pipe=createInterface({input:proc.stdout});
pipe.on("line",line=>{
 let f;
 try {f=JSON.parse(line);} catch {return;}
 if(f.type==="response" && pending.has(f.id)){
  const {resolve,reject}=pending.get(f.id);pending.delete(f.id);
  if(f.success)resolve(f.data||{});else reject(new Error("rpc_rejected_"+f.command));
 } else {history.push(f);}
});
function rpc(type,params={}){
 const k="fixture-"+(++serial);
 return new Promise((resolve,reject)=>{
  pending.set(k,{resolve,reject});
  proc.stdin.write(JSON.stringify({type,id:k,...params})+"\n");
 });
}
function deadline(ms){
 return new Promise((_,reject)=>{const h=setTimeout(()=>reject(new Error("rpc_timeout")),ms);h.unref();});
}
async function inspect(){
 const hello=await rpc("get_protocol_info");
 assert.equal(hello.protocolVersion,1);
 const state=await rpc("get_state");
 assert.equal(state.sessionId,id);
 assert.equal(state.model.provider,"fixture");
 assert.equal(state.model.id,"fixture-chat");
 assert.equal(state.effectivePermissionPreset,"accept-edits");
 assert.equal(state.permissionPresetStatus,"applied");
 await rpc("prompt",{message:phase==="create"?first:follow});
 for(let i=0;i<220 && !history.some(x=>x.type==="agent_settled");i++) await new Promise(r=>setTimeout(r,100));
 assert(history.some(x=>x.type==="agent_settled"));
 const answer=await rpc("get_last_assistant_text");
 assert.equal(answer.text,phase==="create"?"FIXTURE_EDIT_COMPLETE":"FIXTURE_RESUME_COMPLETE");
 assert.equal(await readFile("/work/value.txt","utf8"),"2\n");
 result.toolCalls=history.filter(x=>x.type==="tool_execution_end"&&x.toolName==="write"&&!x.isError).length;
 assert.equal(result.toolCalls,phase==="create"?1:0);
 console.log(JSON.stringify(result));
}
const ended=new Promise((_,reject)=>proc.once("exit",(code,signal)=>reject(new Error("omo_exit_"+(code??signal)))));
try {await Promise.race([inspect(),deadline(32000),ended]);}
catch(error){
 console.error(String(error.message).slice(0,220)+" "+stderr+
  " / events: "+history.slice(-7).map(x=>x.type).join(",")+" / requests: "+result.requests);
 process.exitCode=1;
}finally{
 proc.stdin.end();
 proc.kill("SIGTERM");
 fake.close();
}
