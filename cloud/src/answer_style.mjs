export function sourcesRequested(request){
 if(/(?:без\s+(?:всяких\s+)?|не\s+(?:добавляй|присылай|показывай|давай|пихай|нужны|нужно|нужна|нужен|надо)\s+)(?:ссыл|источник)|(?:перестань|прекрати|убери).{0,25}(?:ссыл|источник)/iu.test(request))return false;
 return /источник|ссылк|\burl\b|адрес.{0,15}сайт|откуда|где.{0,20}наш[её]л/iu.test(request);
}
export function formatAnswer(text,request){
 if(sourcesRequested(request))return text;
 // Preserve URLs inside code: removing them would corrupt examples and programs.
 return text.split(/(```[\s\S]*?```|`[^`\n]+`)/g).map((part,i)=>i%2?part:part
  .replace(/\b(https?)\\:/g,'$1:')
  .replace(/\s*\(\[[^\]\n]+\]\\?\(https?:\/\/[^\s)]+\\?\)\\?\)/g,'')
  .replace(/\[([^\]\n]+)\]\(https?:\/\/[^\s)]+\)/g,(_,label)=>/^[\w.-]+\.[a-z]{2,}$/i.test(label)?'':label)
  .replace(/\s*\(https?:\/\/[^\s)]+\)/g,'')
  .replace(/https?:\/\/[^\s<>]+/g,'')
  .replace(/cite[^]*|【\d+†[^】]*】/g,'')
  .replace(/[ \t]+([.,;:!?])/g,'$1')
 ).join('').replace(/(?:\n|^)(?:источники|ссылки|sources|references)\s*:?\s*$/iu,'').replace(/\n{3,}/g,'\n\n').trim();
}
