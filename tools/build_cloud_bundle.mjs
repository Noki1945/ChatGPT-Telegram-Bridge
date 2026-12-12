// Public runtime payload only. Never package wrangler.toml, .dev.vars or state.
import {build} from '../cloud/node_modules/esbuild/lib/main.js';
import {mkdir,copyFile} from 'node:fs/promises';
import {fileURLToPath} from 'node:url';
const root=new URL('../',import.meta.url),out=new URL('build/cloud-payload/',root);
await mkdir(out,{recursive:true});
await build({entryPoints:[fileURLToPath(new URL('cloud/src/worker.mjs',root))],outfile:fileURLToPath(new URL('worker.mjs',out)),bundle:true,format:'esm',platform:'neutral',external:['node:crypto'],minify:true});
await copyFile(new URL('cloud/schema.sql',root),new URL('schema.sql',out));
