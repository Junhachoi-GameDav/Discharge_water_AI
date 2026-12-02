// Server-only configuration. Never import this module from a client component.
import {readFileSync} from 'node:fs';
import path from 'node:path';
export function runtimeConfig(root=path.resolve(process.cwd(),'../..')) {
 const file=process.env.HYDRO_CONFIG_FILE?path.resolve(root,process.env.HYDRO_CONFIG_FILE):path.join(root,'config.json');
 let raw:any={};
 try { raw=JSON.parse(readFileSync(file,'utf8').replace(/^\uFEFF/,'')); }
 catch(error:any) { if(error.code!=='ENOENT'||process.env.HYDRO_CONFIG_FILE)throw new Error('Cannot read runtime config.json'); }
 if(raw.schemaVersion!==undefined&&raw.schemaVersion!==1)throw new Error('Unsupported config schemaVersion');
 if(raw.paths!==undefined&&(!raw.paths||typeof raw.paths!=='object'||Array.isArray(raw.paths)))throw new Error('Invalid config paths');
 const base=path.dirname(file);
 const resolve=(key:string,fallback:string)=>{const value=raw.paths?.[key]??fallback;if(typeof value!=='string'||!value.trim())throw new Error('Invalid config path: '+key);return path.resolve(base,value);};
 const output=resolve('output','output');
 const configuredPython=process.env.HYDRO_MODEL_PYTHON??raw.paths?.python??'C:/Users/user/anaconda3/envs/mldlstudy/python.exe';
 if(typeof configuredPython!=='string'||!configuredPython.trim())throw new Error('Invalid Python path');
 return {root,configFile:file,output,training:resolve('training','output/processed_training'),snapshot:resolve('snapshot','apps/web/public/data/dashboard.json'),python:path.resolve(base,configuredPython),forecasts:path.join(output,'forecasts'),realtime:path.join(output,'realtime')};
}
