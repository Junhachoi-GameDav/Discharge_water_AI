// npm start honors the same private config.json as Python and PowerShell.
const fs=require('node:fs'),path=require('node:path'),{spawn}=require('node:child_process');
const root=path.resolve(__dirname,'../../..');
const file=process.env.HYDRO_CONFIG_FILE?path.resolve(root,process.env.HYDRO_CONFIG_FILE):path.join(root,'config.json');
let config={};
try {config=JSON.parse(fs.readFileSync(file,'utf8').replace(/^\uFEFF/,''));}
catch(error) {if(error.code!=='ENOENT'||process.env.HYDRO_CONFIG_FILE)throw new Error('Cannot read runtime config.json');}
if(config.schemaVersion!==undefined&&config.schemaVersion!==1)throw new Error('Unsupported config schemaVersion');
const host=config.server?.host??'0.0.0.0',port=config.server?.port??3000;
if(typeof host!=='string'||!host.trim()||!Number.isInteger(port)||port<1||port>65535)throw new Error('Invalid config server host/port');
const child=spawn(process.execPath,[require.resolve('next/dist/bin/next'),'start','--hostname',host,'--port',String(port),...process.argv.slice(2)],{cwd:path.resolve(__dirname,'..'),stdio:'inherit',env:{...process.env,HYDRO_CONFIG_FILE:file}});
child.on('error',()=>{console.error('Cannot start web server');process.exitCode=1;});
child.on('exit',code=>{process.exitCode=code??1;});
for(const signal of ['SIGINT','SIGTERM'])process.on(signal,()=>child.kill(signal));
