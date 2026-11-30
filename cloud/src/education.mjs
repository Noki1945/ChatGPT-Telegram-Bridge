export const EDUCATION_SITES=[
 ['Решу ЕГЭ','sdamgia.ru','https://inf-ege.sdamgia.ru/'],
 ['ФИПИ','fipi.ru','https://fipi.ru/ege/otkrytyy-bank-zadaniy-ege'],
 ['Поляков','kpolyakov.spb.ru','https://kpolyakov.spb.ru/school/ege.htm'],
 ['КЕГЭ','kompege.ru','https://kompege.ru/'],
 ['Учи.ру','uchi.ru','https://uchi.ru/'],
 ['ЯКласс','yaklass.ru','https://www.yaklass.ru/'],
 ['Фоксфорд','foxford.ru','https://foxford.ru/solutions-ege'],
 ['ИнтернетУрок','interneturok.ru','https://interneturok.ru/'],
 ['РЭШ','resh.edu.ru','https://resh.edu.ru/'],
 ['Незнайка','neznaika.info','https://neznaika.info/']
];
export function schoolQuery(text){return /^\s*(?:№|номер\s*)?\d{1,8}\s*$/iu.test(text)||/(?:егэ|огэ|информатик|задани[ея]\s*(?:№|номер|\d))/iu.test(text);}
export const EDUCATION_PROMPT='Учебные задания сначала ищи на этих ресурсах: '+EDUCATION_SITES.map(([name,,url])=>name+' '+url).join('; ')+'. '+
 'Для ЕГЭ по информатике начинай с Решу ЕГЭ, ФИПИ, Полякова и КЕГЭ. Если прислан только номер, по умолчанию ищи ЕГЭ по информатике; маленький номер 1–27 может быть типом задания, а не уникальным ID: уточни вариант или попроси условие, не выдумывай его. '+
 'Номер из другого банка может означать другую задачу. Проверяй совпадение условия и называй источник; прямую ссылку приводи только по явной просьбе. При отсутствии подтверждённого результата скажи «На выбранных учебных сайтах по результатам поиска задание с этим номером не найдено», перечисли реально проверенные ресурсы; недоступные сайты обозначь отдельно. Не утверждай, что номера нигде нет, если проверка неполная. Не подменяй найденное задание придуманным и не обходи вход или оплату. Другие сайты подключай по просьбе пользователя.';
export function searchTool(text){
 const domains=EDUCATION_SITES.map(([,host])=>host);
 const broader=/(?:ищи|поищи|проверь|поиск)[\s\S]{0,40}(?:други[хем]?\s+(?:сайт|источник)|всему\s+интернету|везде)|не\s+ограничивай/iu.test(text);
 const explicitOther=(text.match(/https?:\/\/[^\s]+/g)||[]).some(raw=>{try{const host=new URL(raw).hostname;return !domains.some(d=>host===d||host.endsWith('.'+d));}catch{return false;}});
 return {type:'web_search',...(schoolQuery(text)&&!broader&&!explicitOther?{filters:{allowed_domains:domains}}:{})};
}
