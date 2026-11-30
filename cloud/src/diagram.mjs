// Bounded declarative diagrams. No execution, external renderers, URLs or fonts.
const font={
 A:'01110 10001 10001 11111 10001 10001 10001',B:'11110 10001 10001 11110 10001 10001 11110',C:'01111 10000 10000 10000 10000 10000 01111',
 D:'11110 10001 10001 10001 10001 10001 11110',E:'11111 10000 10000 11110 10000 10000 11111',F:'11111 10000 10000 11110 10000 10000 10000',
 G:'01111 10000 10000 10111 10001 10001 01110',H:'10001 10001 10001 11111 10001 10001 10001',I:'11111 00100 00100 00100 00100 00100 11111',
 J:'00111 00010 00010 00010 10010 10010 01100',K:'10001 10010 10100 11000 10100 10010 10001',L:'10000 10000 10000 10000 10000 10000 11111',
 M:'10001 11011 10101 10101 10001 10001 10001',N:'10001 11001 10101 10011 10001 10001 10001',O:'01110 10001 10001 10001 10001 10001 01110',
 P:'11110 10001 10001 11110 10000 10000 10000',Q:'01110 10001 10001 10001 10101 10010 01101',R:'11110 10001 10001 11110 10100 10010 10001',
 S:'01111 10000 10000 01110 00001 00001 11110',T:'11111 00100 00100 00100 00100 00100 00100',U:'10001 10001 10001 10001 10001 10001 01110',
 V:'10001 10001 10001 10001 10001 01010 00100',W:'10001 10001 10001 10101 10101 10101 01010',X:'10001 10001 01010 00100 01010 10001 10001',
 Y:'10001 10001 01010 00100 00100 00100 00100',Z:'11111 00001 00010 00100 01000 10000 11111',
 0:'01110 10001 10011 10101 11001 10001 01110',1:'00100 01100 00100 00100 00100 00100 01110',2:'01110 10001 00001 00010 00100 01000 11111',
 3:'11110 00001 00001 01110 00001 00001 11110',4:'00010 00110 01010 10010 11111 00010 00010',5:'11111 10000 10000 11110 00001 00001 11110',
 6:'01110 10000 10000 11110 10001 10001 01110',7:'11111 00001 00010 00100 01000 01000 01000',8:'01110 10001 10001 01110 10001 10001 01110',9:'01110 10001 10001 01111 00001 00001 01110'};
export function extractDiagram(text){
  const match=text.match(/```diagram\s*([\s\S]*?)```/);
  if(!match)return {text};
  const clean=text.replace(match[0],'').trim();
  try{
    if(match[1].length>6000)throw Error();
    const spec=JSON.parse(match[1]);
    if(!Array.isArray(spec.nodes)||!spec.nodes.length||spec.nodes.length>8||!Array.isArray(spec.edges)||spec.edges.length>20)throw Error();
    const ids=new Set();
    for(const n of spec.nodes){if(typeof n.id!=='string'||!/^[A-Za-z0-9]{1,8}$/.test(n.id)||ids.has(n.id)||typeof n.label!=='string'||!/^[A-Za-z0-9 ]{1,12}$/.test(n.label))throw Error();ids.add(n.id);}
    for(const e of spec.edges)if(!Array.isArray(e)||e.length!==2||!e.every(id=>ids.has(id)))throw Error();
    return {text:clean||'Схема:',png:renderDiagram(spec)};
  }catch{return {text:clean+'\nНе удалось отрисовать схему. Попросите повторить её текстом.'};}
}
export function renderDiagram(spec){
  const width=400,height=Math.max(130,Math.ceil(spec.nodes.length/2)*90+40),pixels=new Uint8Array(width*height*3);pixels.fill(250);
  function dot(x,y,color=[48,80,140]){x=Math.round(x);y=Math.round(y);if(x>=0&&y>=0&&x<width&&y<height)pixels.set(color,(y*width+x)*3);}
  function line(x,y,a,b){const steps=Math.max(Math.abs(a-x),Math.abs(b-y),1);for(let i=0;i<=steps;i++)dot(x+(a-x)*i/steps,y+(b-y)*i/steps);}
  const positions=Object.fromEntries(spec.nodes.map((n,i)=>[n.id,{x:25+(i%2)*205,y:25+Math.floor(i/2)*90}]));
  for(const [from,to] of spec.edges){const a=positions[from],b=positions[to];const x=a.x+72,y=a.y+25,xx=b.x+72,yy=b.y+25;line(x,y,xx,yy);const angle=Math.atan2(yy-y,xx-x),dist=Math.hypot(xx-x,yy-y);if(dist>0){const edge=Math.min(72/(Math.abs(Math.cos(angle))||1e-9),25/(Math.abs(Math.sin(angle))||1e-9));const ex=xx-Math.cos(angle)*(edge+3),ey=yy-Math.sin(angle)*(edge+3);for(const d of [-.5,.5])line(ex,ey,ex-10*Math.cos(angle+d),ey-10*Math.sin(angle+d));}}
  for(const n of spec.nodes){const {x,y}=positions[n.id];for(let yy=y;yy<y+50;yy++)for(let xx=x;xx<x+145;xx++)dot(xx,yy,[228,237,252]);line(x,y,x+145,y);line(x,y,x,y+50);line(x+145,y,x+145,y+50);line(x,y+50,x+145,y+50);
    const label=n.label.toUpperCase(),start=x+(145-label.length*11)/2;
    [...label].forEach((c,i)=>{const rows=(font[c]||'').split(' ');rows.forEach((row,r)=>[...row].forEach((v,k)=>{if(v==='1')for(let dx=0;dx<2;dx++)for(let dy=0;dy<2;dy++)dot(start+i*11+k*2+dx,y+18+r*2+dy,[22,35,55]);}));});
  }
  return encodePNG(width,height,pixels);
}
const u32=n=>new Uint8Array([n>>>24,(n>>>16)&255,(n>>>8)&255,n&255]);
function concat(...arrays){const out=new Uint8Array(arrays.reduce((n,a)=>n+a.length,0));let offset=0;for(const a of arrays){out.set(a,offset);offset+=a.length;}return out;}
const crcTable=Uint32Array.from({length:256},(_,n)=>{for(let i=0;i<8;i++)n=(n>>>1)^((n&1)?0xedb88320:0);return n>>>0;});
function crc(data){let v=0xffffffff;for(const b of data)v=(v>>>8)^crcTable[(v^b)&255];return (v^0xffffffff)>>>0;}
function chunk(name,data){const body=concat(new TextEncoder().encode(name),data);return concat(u32(data.length),body,u32(crc(body)));}
function encodePNG(w,h,pixels){
  const raw=new Uint8Array(h*(w*3+1));for(let y=0;y<h;y++)raw.set(pixels.subarray(y*w*3,(y+1)*w*3),y*(w*3+1)+1);
  let a=1,b=0;for(const byte of raw){a=(a+byte)%65521;b=(b+a)%65521;}
  const blocks=[new Uint8Array([120,1])];for(let i=0;i<raw.length;i+=65535){const part=raw.subarray(i,i+65535),n=part.length;blocks.push(new Uint8Array([i+n===raw.length?1:0,n&255,n>>>8,(~n)&255,((~n)>>>8)&255]),part);}
  blocks.push(u32(((b<<16)|a)>>>0));
  return concat(new Uint8Array([137,80,78,71,13,10,26,10]),chunk('IHDR',concat(u32(w),u32(h),new Uint8Array([8,2,0,0,0]))),chunk('IDAT',concat(...blocks)),chunk('IEND',new Uint8Array()));
}
