"""The app's two pages: the launch page, and the map with the shell's chrome.

``/`` is the launch page until a launch is chosen (``launch_start``) and the
map after it. Both load their own files from ``/app/`` (``webapp/static/``),
which are shipped, open to any page and never hold anything personal; the
config the shell draws from is in the page itself.
"""
import json
from pathlib import Path

import config
from data.endpoints import DOCS_URL
from ui import palette as P
from web.server import CONTENT_TYPES, _file_under, stylesheet

APP_STATIC = Path(__file__).parent / "static"
PREFIX = "/app/"

_SHELL = '''<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>{title}</title>
<link rel="icon" href="data:,"/>
<link href="{prefix}{css}" rel="stylesheet"/>
</head>
<body class="{body}">
<script>window.STORM_APP = {config};</script>
{extra_scripts}<script src="{prefix}{js}"></script>
</body>
</html>
'''


def _json(value) -> str:
    # never lets a value close the script tag it is in
    return json.dumps(value, separators=(",", ":")).replace("</", "<\\/")


def launch_page(token: str, title: str = "STORM", *, instance_id: str = "") -> bytes:
    """The launch page: the form draws itself from ``launch_form``."""
    page = _SHELL.format(title=title, prefix=PREFIX, css="launch.css", js="launch.js", body="launch",
                         extra_scripts=f'<script src="{PREFIX}restart.js"></script>\n',
                         config=_json({"token": token, "instanceId": instance_id, "version": config.VERSION, "accent": P.ACCENT,
                                       "modes": {"vehicle": P.MODE_VEHICLE, "monitor": P.MODE_MONITOR,
                                                 "viewer": P.MODE_VIEWER, "archive": P.MODE_ARCHIVE}}))
    return page.encode("utf-8")


def shell_head(base: str, token: str, shell_config: dict,
               live_config: dict | None = None, archive_config: dict | None = None, *,
               instance_id: str = "") -> str:
    """The tags that put the shell's chrome on the map page. The shim is the
    bridge's stand-in (web/static/shim.js), which sends the page's calls to the
    server when it has the token."""
    cfg = {"token": token, "instanceId": instance_id, "base": base, "version": config.VERSION, "accent": P.ACCENT,
           "shell": shell_config, "live": live_config, "archive": archive_config, "docsUrl": DOCS_URL}
    extra = ""
    if live_config is not None:
        extra += f'\n  <script src="{base}{PREFIX}live.js"></script>'
    if archive_config is not None:
        extra += (
            f'\n  <script src="{base}{PREFIX}file_picker.js"></script>'
            f'\n  <script src="{base}{PREFIX}archive.js"></script>'
        )
    return ('<meta name="viewport" content="width=device-width, initial-scale=1"/>\n'
            f'  <link href="{base}{PREFIX}shell.css" rel="stylesheet"/>\n'
            f'  <link href="{base}/web/timeseries.css" rel="stylesheet"/>\n'
            f"  <script>window.STORM_WEB = {_json(cfg)};</script>\n"
            f'  <script src="{base}/web/shim.js"></script>\n'
            f'  <script src="{base}/web/timeline.js"></script>\n'
            f'  <script src="{base}{PREFIX}restart.js"></script>\n'
            f'  <script src="{base}{PREFIX}shell.js"></script>\n'
            f'  <script src="{base}/web/timeseries.js"></script>\n'
            f'  <script src="{base}{PREFIX}hazard_panel.js"></script>\n'
            f'  <script src="{base}{PREFIX}soundings.js"></script>\n'
            f'  <script src="{base}{PREFIX}vad.js"></script>\n'
            f'  <script src="{base}{PREFIX}capture.js"></script>'
            f"{extra}")


def trial_page() -> str:
    """Encode and play back short H.264 MP4 clips at 1080p and 4K."""
    return (
        '<!doctype html><html><head><meta charset="utf-8"><title>STORM WebCodecs Trial</title>'
        '<style>body{margin:24px;background:#0d0d14;color:#e8edf5;font:14px/1.5 "Segoe UI",sans-serif}'
        'button{padding:8px 14px;margin-right:8px;background:#1a1c28;color:#e8edf5;border:1px solid #49536f;border-radius:6px;cursor:pointer}'
        'button:hover{background:#26293a}pre{background:#12131c;padding:12px;border-radius:8px;max-width:780px;overflow:auto}'
        'video{display:block;margin-top:12px;max-width:720px;border:1px solid #49536f;border-radius:8px}</style>'
        '<script src="/app/mp4_muxer.js"></script></head><body>'
        '<h2>STORM Video Studio — WebCodecs H.264 Trial</h2>'
        '<p>Tests H.264 WebCodecs encoding + pure-JS ISO-BMFF MP4 muxing at 1080p and 4K.</p>'
        '<div><label>Frame rate <select id="fps"><option>24</option><option selected>30</option>'
        '<option>60</option></select> fps</label> '
        '<button id="t1080">Run 1080p (1920x1080)</button><button id="t4k">Run 4K (3840x2160)</button></div>'
        '<pre id="log">Ready.</pre><div id="out"></div>'
        '<script>(function(){var log=document.getElementById("log"),out=document.getElementById("out");'
        'function write(s){log.textContent+="\\n"+s;}'
        'var activeUrl=null;'
        'async function runTrial(w,h){var fps=Number(document.getElementById("fps").value);'
        'log.textContent="Starting "+w+"x"+h+" at "+fps+" fps...";out.textContent="";'
        'if(activeUrl){URL.revokeObjectURL(activeUrl);activeUrl=null;}'
        'var buttons=document.querySelectorAll("button");buttons.forEach(function(b){b.disabled=true;});'
        'var enc;try{var t0=performance.now(),frames=fps,cfg=await StormMp4Muxer.pickH264Config(w,h,fps);'
        'write("Codec supported: "+cfg.codec+" ("+cfg.hardwareAcceleration+")");'
        'var muxer=new StormMp4Muxer.Mp4Muxer(w,h,fps),canvas=document.createElement("canvas");'
        'canvas.width=w;canvas.height=h;var ctx=canvas.getContext("2d"),encErr=null;'
        'enc=new VideoEncoder({output:function(ch,meta){var buf=new Uint8Array(ch.byteLength);ch.copyTo(buf);'
        'muxer.addSample(buf,ch.type==="key",1/fps,meta&&meta.decoderConfig&&meta.decoderConfig.description);},'
        'error:function(e){encErr=e;}});'
        'enc.configure(cfg);'
        'for(var i=0;i<frames;i++){if(encErr)throw encErr;'
        'ctx.fillStyle="#0d0d14";ctx.fillRect(0,0,w,h);'
        'ctx.fillStyle="#ff9f1c";ctx.beginPath();ctx.arc((i/frames)*w,h/2,Math.round(h/8),0,Math.PI*2);ctx.fill();'
        'ctx.fillStyle="#e8edf5";ctx.font=Math.round(h/24)+"px monospace";ctx.fillText("STORM "+w+"x"+h+" #"+i,40,80);'
        'var vf=new VideoFrame(canvas,{timestamp:Math.round(i*1e6/fps),duration:Math.round(1e6/fps)});'
        'try{enc.encode(vf,{keyFrame:i===0});}finally{vf.close();}if(enc.encodeQueueSize>4)await enc.flush();}'
        'await enc.flush();enc.close();if(encErr)throw encErr;'
        'var mp4=muxer.finalize(),blob=new Blob([mp4],{type:"video/mp4"}),url=activeUrl=URL.createObjectURL(blob);'
        'write("Done in "+Math.round(performance.now()-t0)+" ms -> "+mp4.byteLength+" bytes");'
        'var a=document.createElement("a");a.href=url;a.download="storm_trial_"+w+"x"+h+".mp4";a.textContent="Download "+a.download;'
        'var v=document.createElement("video");v.controls=true;'
        'v.addEventListener("loadeddata",function(){if(activeUrl===url)'
        'write("Decoded "+v.videoWidth+"x"+v.videoHeight+", "+v.duration.toFixed(3)+" s");},{once:true});'
        'v.addEventListener("error",function(){if(activeUrl===url)write("FAIL: MP4 playback failed.");},{once:true});'
        'v.src=url;out.append(a,v);'
        '}catch(e){write("FAIL: "+(e&&e.message||e));}'
        'finally{if(enc&&enc.state!=="closed")enc.close();buttons.forEach(function(b){b.disabled=false;});}}'
        'document.getElementById("t1080").onclick=function(){runTrial(1920,1080);};'
        'document.getElementById("t4k").onclick=function(){runTrial(3840,2160);};})();</script>'
        '</body></html>'
    )


def asset(path: str):
    """``(status, body, content type, cache)`` for a file of /app/, or None."""
    if not path.startswith(PREFIX):
        return None
    file = _file_under(APP_STATIC, path[len(PREFIX):])
    if file is None:
        return 404, b"not found", "text/plain", "no-store"
    body = stylesheet(file) if file.suffix == ".css" else file.read_bytes()
    return 200, body, CONTENT_TYPES.get(file.suffix.lower(), "application/octet-stream"), "no-cache"
