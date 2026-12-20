const {execFileSync}=require('node:child_process');const fs=require('node:fs');
fs.mkdirSync('prototype/assets/vendor',{recursive:true});
fs.copyFileSync('node_modules/lucide/dist/umd/lucide.js','prototype/assets/vendor/lucide.js');
execFileSync(process.execPath,['node_modules/tailwindcss/lib/cli.js','-c','tailwind.config.cjs','-i','prototype/assets/input.css','-o','prototype/assets/app.css','--minify'],{stdio:'inherit'});
// Version local assets by their content so new HTML never reuses an older script.
const {createHash}=require('node:crypto');
for(const htmlPath of ['prototype/index.html','prototype/collect.html']){
 if(!fs.existsSync(htmlPath))continue;
 const html=fs.readFileSync(htmlPath,'utf8').replace(/(src|href)="(\/assets\/[^"?]+)(?:\?[^\"]*)?"/g,(match,attribute,asset)=>{const path='prototype'+asset;if(!fs.existsSync(path))return match;const version=createHash('sha256').update(fs.readFileSync(path)).digest('hex').slice(0,12);return `${attribute}="${asset}?v=${version}"`;});
 fs.writeFileSync(htmlPath,html);
}
