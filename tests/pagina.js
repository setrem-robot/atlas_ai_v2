"use strict";
// Roda o script da pagina com um navegador minimo de mentira e um servidor
// falso, e escreve em JSON o que aconteceu. Uso: node pagina.js script.js caso
const fs = require("fs");
const elementos = {}, pedidos = [];
let relogios = 0;
function elemento() {
  return { value: "", textContent: "", innerHTML: "", className: "", hidden: false, open: false,
    options: [], selectedIndex: 0, style: {}, dataset: {}, classList: { toggle() {} },
    append(o) { this.options.push(o); if (this.options.length === 1) this.value = o.value; },
    appendChild() {}, addEventListener() {}, querySelector() { return null; } };
}
global.document = { hidden: false, createElement: elemento, querySelectorAll: () => [],
  getElementById: (id) => (elementos[id] = elementos[id] || elemento()) };
global.window = global;
global.confirm = () => true;
global.setInterval = () => { relogios++; return relogios; };
global.clearInterval = (r) => { if (r) relogios--; };
const estado = { vozes: [{ key: "cadu", descricao: "Cadu" }, { key: "dii", descricao: "Dii" }],
  personas: ["atlas", "outra"], config: { ROBOTEYE_LLM_MODEL: "qwen" }, conversa: {} };
const robo = { temperatura: null, memoria: null, disco: null, carga: null, ligado_ha: 1, servicos: {},
  bluetooth: { conectado: true, aparelhos: ["<img src=x onerror=alert(1)>"] }, versao: null, controle: {} };
const casos = { status: 200, "/api/state": estado, "/api/robo": robo, "/api/config": { salvo: 1 },
  "/api/atualizar": { erro: "sudo recusou" } };
global.fetch = async (rota, op) => {
  pedidos.push([rota, op.body ? JSON.parse(op.body) : null]);
  return { ok: casos.status === 200, status: casos.status, json: async () => casos[rota] || { erro: "PIN" } };
};
const passos = {
  salvar: "PIN='1'; await carregar(); $('ROBOTEYE_VOICE_GAIN').value='1.5'; await salvar();",
  atualizar: "await atualizar();",
  nome: "$('ajustes').open = true; await atualizarPainel();",
  pinVelho: "$('pin').value='1'; await entrar(); casos.status = 401; await atualizarConversa();",
};
const codigo = fs.readFileSync(process.argv[2], "utf8");
new Function("casos", `return (async () => { ${codigo}\n ${passos[process.argv[3]]} })()`)(casos).then(() => {
  const vistos = Object.fromEntries(Object.entries(elementos).map(([id, e]) =>
    [id, { texto: e.textContent, html: e.innerHTML, classe: e.className, escondido: e.hidden, valor: e.value }]));
  console.log(JSON.stringify({ pedidos, relogios, vistos }));
});
