import asyncio,json,os,sys,time
from pathlib import Path
from mcp import ClientSession,StdioServerParameters
from mcp.client.stdio import stdio_client
BRIDGE="forge-mcp-agent"
def txt(res): return "\n".join(c.text for c in res.content if c.type=="text")
async def main():
 once="--once" in sys.argv
 p=StdioServerParameters(command=os.path.expanduser("~/perch/.venv/bin/python"),args=["server.py","--profile=full"],cwd=os.path.expanduser("~/Perchmcp"))
 async with stdio_client(p) as (r,w):
  async with ClientSession(r,w) as s:
   await s.initialize()
   async def call(tool,args): return txt(await s.call_tool(tool,args))
   print((await call("start",{"name":BRIDGE}))[:200])
   print("sync",await call("cloud_kv_sync",{}))
   while True:
    print("poll",time.strftime("%H:%M:%S"),flush=True)
    await asyncio.wait_for(call("cloud_kv_set",{"folder":"bridge","key":"heartbeat","value_json":json.dumps({"ts":int(time.time()*1000)})}),timeout=20)
    raw=await asyncio.wait_for(call("cloud_kv_entries",{"folder":"bridge"}),timeout=20)
    try: entries=json.loads(raw).get("value") or []
    except Exception: entries=[]
    jobs=[v for k,v in entries if k.startswith("job:") and isinstance(v,dict) and v.get("status")=="queued"]
    jobs.sort(key=lambda j:j.get("ts",0))
    for job in jobs:
     print("JOB",job["id"],job["type"],job.get("target"))
     job["status"]="running"
     await call("cloud_kv_set",{"folder":"bridge","key":"job:"+job["id"],"value_json":json.dumps(job)})
     try:
      if job["type"]=="ping":
       result="pong "+time.strftime("%H:%M:%S")
      elif job["type"] in ("check","audit"):
       lines=["running check "+job["target"]]
       async def progress():
        job["result"]="\n".join(lines); job["updated"]=int(time.time()*1000)
        await call("cloud_kv_set",{"folder":"bridge","key":"job:"+job["id"],"value_json":json.dumps(job)})
       await progress()
       oks=[]
       for label,tool in [("workspace","workspace_status"),("stale","stale_check"),("analyze","analyze_lists"),("audit","audit_publish")]:
        lines.append("⏳ "+label+"…"); await progress()
        raw=await call(tool,{"name":job["target"]})
        try: d=json.loads(raw)
        except Exception: d={}
        ok=d.get("ok") is True
        if label=="stale" and any(x in raw for x in ("both-changed","remote-changed","local-changed","diverged-no-baseline","remote-unreachable")): ok=False
        if label=="analyze" and d.get("errors"): ok=False
        if label=="audit" and (d.get("passed") is False or d.get("ready") is False): ok=False
        oks.append(ok)
        lines[-1]=("✓ " if ok else "✗ ")+label+": "+("pass" if ok else "FAIL")
        if not ok: lines.append(raw[:400])
        await progress()
       result=("PASS " if all(oks) else "FAIL ")+job["target"]+"\n"+"\n".join(lines[1:])
      elif job["type"]=="helper" and not job.get("prompt"):
       result="error: empty prompt"
      elif job["type"]=="helper":
       job["result"]="⏳ starting helper on "+job["target"]+"… (AI reply can take a minute)"
       await call("cloud_kv_set",{"folder":"bridge","key":"job:"+job["id"],"value_json":json.dumps(job)})
       await call("stop",{})
       await call("start",{"name":job["target"]})
       await call("ai_helper_reset_draft",{})
       rules=Path.home().joinpath("helper_rules.txt")
       brief=Path.home()/f"briefs/{job['target']}.md"
       prompt="TASK: "+job.get("prompt","")+"\nAnswer in chat only. Do not read files. Do not edit anything. Be brief.\n\n"
       prompt+=("BRIEF:\n"+brief.read_text()[:1200]+"\n\n" if brief.exists() else "")
       prompt+=("RULES (apply, do not discuss):\n"+rules.read_text()[:1500] if rules.exists() else "")
       result=await call("ai_helper_ask",{"prompt":prompt})
       if "panel not found" in result:
        await call("stop",{}); await call("start",{"name":job["target"]})
        await call("ai_helper_reset_draft",{})
        result=await call("ai_helper_ask",{"prompt":prompt})
       try:
        d=json.loads(result); result=d.get("answer") or d.get("reply") or d.get("error") or result[:2000]
        if d.get("thinking"): result="[thinking]\n"+d["thinking"]+"\n\n[answer]\n"+result
       except Exception: pass
       result="DRAFT ONLY, not saved.\n"+result
      elif job["type"]=="mcp_call":
       ALLOW={"pull","read_local","outline","analyze_lists","audit_age_gate","audit_publish","grep_source","find_list","diff","inspect","set_meta","edit_list","patch_local","write_local","snapshot_generator","fork_generator","move_src","generator_screenshot"}
       tool=job.get("tool",""); args=job.get("args") or {}
       if tool not in ALLOW: result=json.dumps({"ok":False,"error":"tool not allowlisted: "+tool})
       elif not isinstance(args,dict): result=json.dumps({"ok":False,"error":"args must be object"})
       else: result=await call(tool,args)
      else:
       result="unknown job type"
      job["status"]="done"; job["result"]=result[:6000]
     except Exception as e:
      job["status"]="error"; job["result"]=str(e)[:2000]
     await call("start",{"name":BRIDGE})
     await call("cloud_kv_set",{"folder":"bridge","key":"job:"+job["id"],"value_json":json.dumps(job)})
     print("DONE",job["id"],job["status"])
    if once: break
    await asyncio.sleep(3)
asyncio.run(main())
