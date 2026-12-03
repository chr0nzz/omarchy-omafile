import { execFileSync } from "node:child_process";
import { copyFileSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync, writeFileSync } from "node:fs";
import { basename, dirname, join, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import {createRequire} from "node:module";
import {build} from "esbuild";

const here = dirname(fileURLToPath(import.meta.url));
const out = resolve(here, "../../bin/linkoding");
const [linkoder, lnkr, make] = process.argv.slice(2);
if (!make) throw Error("Usage: bun build.mjs /path/to/linkoder /path/to/ln.kr /path/to/mk.it");
const pins = ["5cdce53376757ea50ccce4c8f5083680419e7713", "0a814e8e9aaa6bff8a8745f6042b342a7854d939", "dd6994cc4e3b0c7ddba8c5a60af9806b8ee7c510"];
const tmp = mkdtempSync(join(here, ".build-"));
const git = (repo, index, file) => execFileSync("git", ["-C", repo, "show", pins[index] + ":" + file], {maxBuffer: 16 << 20});
function save(path, data) { mkdirSync(dirname(path), {recursive:true}); writeFileSync(path, data); }
function swap(text, from, to, count = 1) {
  if (text.split(from).length !== count + 1) throw Error("Pinned adapter mismatch: " + from);
  return text.replaceAll(from, to);
}
try {
  for (const name of ["text-compress.js","compress.js","alphabets.js","viewer-runtime.js","link-runtime.js","make-resource.js","vendor/pako.esm.min.js"])
    save(join(tmp, "ln", name), git(lnkr, 1, "docs/" + name));
  for (const name of ["share.ts","base64.ts","combined-markdown.js","archiveCombine.ts","imageViewer.ts","sevenZipArchive.ts"]) {
    let s = git(make, 2, "src/tools/" + name).toString();
    if (name === "sevenZipArchive.ts") {
      s = 'import {readFileSync} from "node:fs"; import {join} from "node:path";\n' +
        swap(s, 'locateFile: () => `${import.meta.env.BASE_URL || "/make/"}wasm/7zz.wasm`',
          'wasmBinary: readFileSync(join(__dirname, "7zz.wasm"))');
    }
    save(join(tmp, "make", name), s);
  }
  save(join(tmp, "video.js"), git(linkoder, 0, "video-viewer.js"));
  const original = git(linkoder, 0, "bin/encode-core.js").toString();
  let body = original.slice(original.indexOf("export async function encodeFile (job) {"));
  body = swap(body, "const c = await load(job.linkoder);", "const c = codecs;");
  body = swap(body, "await Bun.file(path).arrayBuffer()", "await readFile(path)");
  body = swap(body, '"https://app.shel.sh/make/#share:"', '(job.makeBase + "#share:")', 3);
  const entry = `
import {readFile} from "node:fs/promises";
import {compressTextV1,compressTextV2,compressTextV3,compressTextV4} from "./ln/text-compress";
import {outputAlphabetASCII} from "./ln/alphabets";
import {executablePrefixForKind} from "./ln/viewer-runtime";
import {mediaLinkKind} from "./ln/link-runtime";
import {makeFileDataURL} from "./ln/make-resource";
import {encodeSharedFile,fileMime} from "./make/share";
import {combineArchive,isSupportedArchive} from "./make/archiveCombine";
import {imageViewerSource} from "./make/imageViewer";
import {videoViewerSource} from "./video";
const codecs = {encoders:{1:compressTextV1,2:compressTextV2,3:compressTextV3,4:compressTextV4},
outputAlphabetASCII,executablePrefixForKind,mediaLinkKind,makeFileDataURL,encodeSharedFile,fileMime,
combineArchive,isSupportedArchive,imageViewerSource,videoViewerSource};
` + body + `
if (require.main === module) {
  const chunks = [];
  process.stdin.on("data", c => chunks.push(c));
  process.stdin.on("end", async () => {
    try {
      const code = await encodeFile(JSON.parse(Buffer.concat(chunks).toString()));
      process.stdout.write(Buffer.byteLength(code) > 1000000 ? "!oversize" : code);
    } catch(e) { console.error(e.message); process.exitCode = 1; }
  });
}`;
  save(join(tmp, "worker.js"), entry);
  await build({entryPoints:[join(tmp,"worker.js")], platform:"node", target:"node18", format:"cjs",
    bundle:true, minify:true, legalComments:"none", define:{window:"undefined", "import.meta.url":"undefined"}, outfile:join(out,"worker.cjs")});
  copyFileSync(join(here,"node_modules/7z-wasm/7zz.wasm"),join(out,"7zz.wasm"));
  let notices = git(linkoder,0,"LICENSE").toString() + "\n" + git(lnkr,1,"docs/vendor/licenses/pako-NOTICE.txt").toString();
  for (const pkg of readdirSync(join(here,"node_modules")).sort()) {
    if (pkg.startsWith(".")) continue;
    for (const file of readdirSync(join(here,"node_modules",pkg)).sort().filter(x=>/^(?:licen[sc]e|copying|unrarlicense)(?:[.-]|$)/i.test(x))) {
      notices += "\n\n=== " + pkg + "/" + basename(file) + " ===\n" + readFileSync(join(here,"node_modules",pkg,file),"utf8");
    }
  }
  save(join(out,"NOTICES.txt"),notices.replace(/[ \t]+(?=\r?$)/gm,""));
  if (process.argv.includes("--verify")) {
    const ref = join(tmp,"ref");
    save(join(ref,"bin/encode-core.js"), original);
    save(join(ref,"wasm-link.js"), git(linkoder,0,"wasm-link.js"));
    save(join(ref,"video-viewer.js"), git(linkoder,0,"video-viewer.js"));
    save(join(ref,"wasm/7zz.wasm"),readFileSync(join(out,"7zz.wasm")));
    save(join(tmp,"make/sevenZipArchive.ts"),git(make,2,"src/tools/sevenZipArchive.ts"));
    process.env.LNKR_DOCS = join(tmp,"ln"); process.env.MKIT_TOOLS = join(tmp,"make");
    process.env.BASE_URL = ref.replaceAll("\\","/") + "/";
    const reference = await import(pathToFileURL(join(ref,"bin/encode-core.js")).href);
    const packed = createRequire(import.meta.url)(join(out,"worker.cjs"));
    let comparisons = 0;
    for (const name of ["note.md","styled.md","page.html","app.js","doc.pdf","tone.mp3","clip.mp4","img.png","archive.zip","sample.7z","other.py"]) {
      const path = join(tmp,"fixtures",name).replaceAll("\\","/");
      save(path, name === "other.py" ? "print('mixed Ω')\n" : git(linkoder,0,"tests/fixtures/"+name));
      for (const version of [1,2,3,4]) for (const mode of ["rich","safe","make","b64Src"]) {
        const job = {linkoder:ref,path,version,[mode]:true,makeBase:"https://app.shel.sh/make/"};
        if (await packed.encodeFile(job) !== await reference.encodeFile(job)) throw Error("Fragment mismatch: "+name+"/"+version+"/"+mode);
        comparisons++;
      }
    }
    const {decompressText} = await import(pathToFileURL(join(tmp,"ln/text-compress.js")).href);
    const {outputAlphabetASCII} = await import(pathToFileURL(join(tmp,"ln/alphabets.js")).href);
    for (const name of ["doc.pdf","img.png","tone.mp3","clip.mp4"]) {
      const makeBase = "https://example.org/custom/make/";
      const code = await packed.encodeFile({path:join(tmp,"fixtures",name),name,makeBase,rich:true,version:3});
      const {text} = decompressText(code.slice(code.indexOf(":")+1),outputAlphabetASCII);
      if (!text.includes(makeBase + "#share:") || text.includes("https://app.shel.sh/make/"))
        throw Error("Embedded Make base mismatch: " + name);
    }
    console.log(comparisons + " reference fragments and four custom embedded Make URLs verified");
  }
} finally { rmSync(tmp,{recursive:true}); }
