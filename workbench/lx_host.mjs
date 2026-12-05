#!/usr/bin/env node
// LX protocol adapter. vm is defense in depth, not an OS security boundary.
// Import only trusted scripts; no process, require, filesystem or host objects
// are exposed. Every bridge argument/result crosses as JSON primitives.
import vm from 'node:vm';
import fs from 'node:fs';
import crypto from 'node:crypto';
import http from 'node:http';
import https from 'node:https';
import dns from 'node:dns/promises';
import { BlockList, isIP } from 'node:net';

const [command, scriptPath, payloadText = '{}'] = process.argv.slice(2);
const limit = command === 'inspect' ? 8000 : 15000;
let finished = false;
function finish(value) {
  if (finished) return;
  finished = true;
  process.stdout.write(JSON.stringify(value), () => process.exit(0));
}
const watchdog = setTimeout(() => finish({ok: false, error: 'LX 脚本执行超时'}), limit);
const blocked = new BlockList();
for (const [ip, bits] of [['0.0.0.0',8],['10.0.0.0',8],['100.64.0.0',10],['127.0.0.0',8],['169.254.0.0',16],['172.16.0.0',12],['192.0.0.0',24],['192.0.2.0',24],['192.168.0.0',16],['198.18.0.0',15],['198.51.100.0',24],['203.0.113.0',24],['224.0.0.0',3]]) blocked.addSubnet(ip,bits,'ipv4');
const globalV6 = new BlockList(); globalV6.addSubnet('2000::',3,'ipv6');
for (const [ip,bits] of [['2001::',23],['2001:db8::',32],['2002::',16],['3fff::',20]]) blocked.addSubnet(ip,bits,'ipv6');
const fakeIpV4 = new BlockList(); fakeIpV4.addSubnet('198.18.0.0',15,'ipv4');
const fakeIpV6 = new BlockList(); fakeIpV6.addSubnet('2001:2::',48,'ipv6');
function publicIP(ip, allowFakeIp = false) {
  const family = isIP(ip);
  if (allowFakeIp && ((family === 4 && fakeIpV4.check(ip,'ipv4')) || (family === 6 && fakeIpV6.check(ip,'ipv6')))) return true;
  return family === 4 ? !blocked.check(ip,'ipv4') : family === 6 && globalV6.check(ip,'ipv6') && !blocked.check(ip,'ipv6');
}
async function requestURL(raw, options = {}, depth = 0) {
  const url = new URL(raw);
  if (!['http:','https:'].includes(url.protocol) || url.username || url.password || depth > 4) throw Error('不允许的网络地址');
  const host = url.hostname.replace(/^\[|\]$/g,'').toLowerCase();
  const hostIsIp = Boolean(isIP(host));
  if (!hostIsIp && (host === 'localhost' || /\.(local|localhost|internal|lan)$/.test(host))) throw Error('禁止访问内网或保留地址');
  const addresses = hostIsIp ? [{address:host, family:isIP(host)}] : await dns.lookup(host,{all:true});
  const allowFakeIp = !hostIsIp && host.includes('.');
  if (!addresses.length || addresses.some(a => !publicIP(a.address, allowFakeIp))) throw Error('禁止访问内网或保留地址');
  let body = options.body;
  const headers = {};
  for (const [key,value] of Object.entries(options.headers || {})) {
    if (!/^(host|connection|content-length|transfer-encoding|proxy-.*)$/i.test(key)) headers[key] = String(value);
  }
  if (options.form) { body = new URLSearchParams(options.form).toString(); headers['Content-Type'] = 'application/x-www-form-urlencoded'; }
  if (options.formData) {
    const boundary = 'lx-' + crypto.randomBytes(12).toString('hex');
    body = Object.entries(options.formData).map(([k,v]) => `--${boundary}\r\nContent-Disposition: form-data; name="${k.replace(/["\r\n]/g,'')}"\r\n\r\n${v}\r\n`).join('') + `--${boundary}--\r\n`;
    headers['Content-Type'] = `multipart/form-data; boundary=${boundary}`;
  }
  if (body && typeof body === 'object') body = JSON.stringify(body);
  return await new Promise((resolve,reject) => {
    const transport = url.protocol === 'https:' ? https : http;
    const req = transport.request(url, {method:options.method || 'GET', headers, agent:false,
      lookup: (_h,opts,cb) => opts.all ? cb(null,[addresses[0]]) : cb(null,addresses[0].address,addresses[0].family)}, res => {
      if ([301,302,303,307,308].includes(res.statusCode) && res.headers.location) {
        res.resume();
        // Never forward credentials across a redirect.
        resolve(requestURL(new URL(res.headers.location,url).href, {timeout:options.timeout}, depth+1)); return;
      }
      const chunks=[]; let size=0;
      res.on('data', chunk => { size += chunk.length; if (size > 4*1024*1024) res.destroy(Error('响应过大')); else chunks.push(chunk); });
      res.on('error',reject);
      res.on('end', () => {
        let body = Buffer.concat(chunks).toString('utf8');
        try { body = JSON.parse(body); } catch {}
        resolve({statusCode:res.statusCode, headers:res.headers, body});
      });
    });
    req.setTimeout(Math.min(Number(options.timeout)||5000,5000), () => req.destroy(Error('请求超时')));
    req.on('error',reject); req.end(body == null ? undefined : String(body));
  });
}

try {
  if (!['inspect','resolve'].includes(command)) throw Error('命令必须为 inspect 或 resolve');
  const code = fs.readFileSync(scriptPath,'utf8');
  if (Buffer.byteLength(code) > 1024*1024) throw Error('脚本超过 1 MiB');
  const metadata = {};
  for (const key of ['name','version','description','author','homepage']) metadata[key] = code.match(new RegExp('@'+key+'\\s+([^\\r\\n]+)'))?.[1].replace(/\s*\*\/$/,'').trim() || '';
  metadata.name ||= 'LX 自定义源';
  let init, result, resultError;
  const timers = new Map();
  let timerId = 0;
  const context = vm.createContext(Object.create(null), {codeGeneration:{strings:false,wasm:false}, microtaskMode:'afterEvaluate'});
  const run = text => vm.runInContext(text,context,{timeout:1000});
  function deliver(id,error,response) {
    try { run(`globalThis.__deliver(${JSON.stringify(id)},${JSON.stringify(error)},${JSON.stringify(response ?? null)})`); }
    catch (e) { finish({ok:false,error:'LX 回调失败：'+e.message}); }
  }
  // The bridge never throws host-realm errors into the guest.
  context.__bridge = (op, text) => {
    try {
      const a = JSON.parse(text);
      let value = null;
      if (op === 'send') { if (a[0] === 'inited' && init === undefined) init = a[1]; }
      else if (op === 'result') result = a[0];
      else if (op === 'error') resultError = String(a[0]);
      else if (op === 'request') requestURL(a[1],a[2]).then(r=>deliver(a[0],null,r),e=>deliver(a[0],String(e.message),null));
      else if (op === 'timer') { const id = ++timerId; timers.set(id,setTimeout(()=>{timers.delete(id); deliver(a[0],null,null);},Math.min(Math.max(Number(a[1])||0,0),limit))); value=id; }
      else if (op === 'clear') { clearTimeout(timers.get(a[0])); timers.delete(a[0]); }
      else if (op === 'from') value = [...Buffer.from(a[0],a[1] || 'utf8')];
      else if (op === 'string') value = Buffer.from(a[0]).toString(a[1] || 'utf8');
      else if (op === 'md5') value = crypto.createHash('md5').update(typeof a[0] === 'string' ? a[0] : Buffer.from(a[0])).digest('hex');
      else if (op === 'random') value = [...crypto.randomBytes(Math.min(Math.max(Number(a[0])||0,0),65536))];
      else if (op === 'aes') { const cipher=crypto.createCipheriv(a[1],Buffer.from(a[2]),a[3] == null || !a[3].length ? null : Buffer.from(a[3])); value=[...Buffer.concat([cipher.update(Buffer.from(a[0])),cipher.final()])]; }
      else if (op === 'rsa') value=[...crypto.publicEncrypt({key:a[1],padding:crypto.constants.RSA_NO_PADDING},Buffer.from(a[0]))];
      else throw Error('不支持的工具');
      return JSON.stringify({value});
    } catch(e) { return JSON.stringify({error:String(e.message)}); }
  };
  run(`(() => {
    const bridge = globalThis.__bridge; delete globalThis.__bridge;
    const invoke = (op,args) => { const r=JSON.parse(bridge(op,JSON.stringify(args))); if(r.error) throw new Error(r.error); return r.value; };
    const callbacks = new Map(); let next=0; let handler;
    const bytes = value => typeof value === 'string' ? value : Array.from(value);
    const buffer = {from:(v,e)=>new Uint8Array(invoke('from',[bytes(v),e])),bufToString:(v,e)=>invoke('string',[bytes(v),e])};
    globalThis.__deliver=(id,error,response)=>{const cb=callbacks.get(id); callbacks.delete(id); if(cb) cb(error ? new Error(error):null,response,response?.body);};
    globalThis.setTimeout=(cb,ms,...args)=>{const id=++next; callbacks.set(id,()=>cb(...args)); return invoke('timer',[id,ms]);};
    globalThis.clearTimeout=id=>invoke('clear',[id]);
    globalThis.console=Object.freeze({log(){},info(){},warn(){},error(){},debug(){}});
    globalThis.lx = {
      env:'desktop', version:'2.0.0', currentScriptInfo:${JSON.stringify(metadata)},
      EVENT_NAMES:{inited:'inited',request:'request',updateAlert:'updateAlert'},
      on:(event,fn)=>{if(event==='request') handler=fn;},
      send:(event,data)=>{invoke('send',[event,data]); return Promise.resolve();},
      request:(url,options,cb)=>{const id=++next;callbacks.set(id,cb);invoke('request',[id,url,options||{}]);return ()=>callbacks.delete(id);},
      utils:{buffer,crypto:{md5:v=>invoke('md5',[bytes(v)]),randomBytes:n=>new Uint8Array(invoke('random',[n])),
        aesEncrypt:(v,m,k,i)=>new Uint8Array(invoke('aes',[bytes(v),m,bytes(k),i==null?null:bytes(i)])),
        rsaEncrypt:(v,k)=>new Uint8Array(invoke('rsa',[bytes(v),k]))}}
    };
    globalThis.window=globalThis;
    globalThis.__resolve=async payload=>{try {if(!handler) throw new Error('未注册 request 回调');invoke('result',[await handler(payload)]);}catch(e){invoke('error',[String(e.message||e)]);}};
  })()`);
  run(code);
  const waitUntil = async predicate => { while (!predicate()) { await new Promise(r=>setTimeout(r,10)); run('void 0'); } };
  await waitUntil(()=>init !== undefined);
  if (!init || typeof init !== 'object' || !init.sources) throw Error('inited 缺少 sources 声明');
  const sources = Array.isArray(init.sources) ? init.sources.map(s=>typeof s==='string'?{id:s}:s) : Object.entries(init.sources).map(([id,s])=>({...s,id}));
  if (!sources.length || sources.some(s=>!s || typeof (s.id || s.source) !== 'string')) throw Error('sources 声明无效');
  const normalized = sources.map(s=>({...s,id:s.id||s.source}));
  if (command === 'inspect') finish({ok:true,...metadata,sources:normalized,error:''});
  else {
    const payload=JSON.parse(payloadText);
    run(`globalThis.__resolve(${JSON.stringify(payload)})`);
    await waitUntil(()=>result !== undefined || resultError !== undefined);
    if(resultError) throw Error(resultError);
    const resolved=typeof result==='string'?{url:result}:result;
    const url=new URL(resolved?.url);
    if(!['http:','https:'].includes(url.protocol) || url.username || url.password) throw Error('音频地址必须为 HTTP/HTTPS');
    finish({ok:true,url:url.href,quality:resolved.quality||payload.info?.type||'128k',headers:resolved.headers||{},error:''});
  }
} catch(e) { finish({ok:false,error:'LX 脚本错误：'+String(e.message)}); }
