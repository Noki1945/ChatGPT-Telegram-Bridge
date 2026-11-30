import test from 'node:test';
import assert from 'node:assert/strict';
import {inflateSync} from 'node:zlib';
import {extractDiagram} from '../src/diagram.mjs';
test('bounded diagram becomes a valid RGB PNG without leaking its JSON',()=>{
 const result=extractDiagram('Legend\n```diagram\n'+JSON.stringify({nodes:[{id:'A',label:'PC'},{id:'B',label:'CLOUD'}],edges:[['A','B']]})+'\n```');
 assert.equal(result.text,'Legend');assert.deepEqual([...result.png.slice(0,8)],[137,80,78,71,13,10,26,10]);
 const view=new DataView(result.png.buffer);assert.equal(view.getUint32(16),400);assert.equal(view.getUint32(20),130);
 let offset=8,compressed;
 while(offset<result.png.length){const n=view.getUint32(offset),type=new TextDecoder().decode(result.png.slice(offset+4,offset+8));if(type==='IDAT')compressed=result.png.slice(offset+8,offset+8+n);offset+=n+12;}
 const rgb=inflateSync(compressed);assert.equal(rgb.length,130*1201);assert(rgb.some(x=>x===48));
});
test('invalid, oversized and executable-looking diagram input is rejected',()=>{
 for(const spec of [{nodes:Array(9).fill({id:'A',label:'A'}),edges:[]},{nodes:[{id:'A',label:'<script>'}],edges:[]},{nodes:[{id:'A',label:'OK'}],edges:[['A','missing']]}]){
  const result=extractDiagram('```diagram\n'+JSON.stringify(spec)+'```');assert.equal(result.png,undefined);assert(!result.text.includes('<script>'));
 }
 assert.equal(extractDiagram('ordinary text').text,'ordinary text');
});
