// Company and model-family logos from LobeHub Icons (@lobehub/icons-static-svg,
// MIT licence). The logos are trademarks of their owners; Asrār shows them only
// to identify who makes or hosts a model.
import anthropicSvg from "@lobehub/icons-static-svg/icons/anthropic.svg?raw";
import claudeSvg from "@lobehub/icons-static-svg/icons/claude-color.svg?raw";
import cohereSvg from "@lobehub/icons-static-svg/icons/cohere-color.svg?raw";
import deepseekSvg from "@lobehub/icons-static-svg/icons/deepseek-color.svg?raw";
import geminiSvg from "@lobehub/icons-static-svg/icons/gemini-color.svg?raw";
import gemmaSvg from "@lobehub/icons-static-svg/icons/gemma-color.svg?raw";
import googleSvg from "@lobehub/icons-static-svg/icons/google-color.svg?raw";
import grokSvg from "@lobehub/icons-static-svg/icons/grok.svg?raw";
import groqSvg from "@lobehub/icons-static-svg/icons/groq.svg?raw";
import huggingfaceSvg from "@lobehub/icons-static-svg/icons/huggingface-color.svg?raw";
import kimiSvg from "@lobehub/icons-static-svg/icons/kimi-color.svg?raw";
import liquidSvg from "@lobehub/icons-static-svg/icons/liquid.svg?raw";
import metaSvg from "@lobehub/icons-static-svg/icons/meta-color.svg?raw";
import microsoftSvg from "@lobehub/icons-static-svg/icons/microsoft-color.svg?raw";
import minimaxSvg from "@lobehub/icons-static-svg/icons/minimax-color.svg?raw";
import mistralSvg from "@lobehub/icons-static-svg/icons/mistral-color.svg?raw";
import museSvg from "@lobehub/icons-static-svg/icons/muse-color.svg?raw";
import nvidiaSvg from "@lobehub/icons-static-svg/icons/nvidia-color.svg?raw";
import ollamaSvg from "@lobehub/icons-static-svg/icons/ollama.svg?raw";
import openaiSvg from "@lobehub/icons-static-svg/icons/openai.svg?raw";
import openrouterSvg from "@lobehub/icons-static-svg/icons/openrouter.svg?raw";
import perplexitySvg from "@lobehub/icons-static-svg/icons/perplexity-color.svg?raw";
import qwenSvg from "@lobehub/icons-static-svg/icons/qwen.svg?raw";
import togetherSvg from "@lobehub/icons-static-svg/icons/together-color.svg?raw";
import xaiSvg from "@lobehub/icons-static-svg/icons/xai.svg?raw";
import zhipuSvg from "@lobehub/icons-static-svg/icons/zhipu-color.svg?raw";

// mark: the colour of one-colour parts on a plain surface (lists, menus,
// chips); the default is the text colour. Logos show bare, with no tile.
// bg, fg: the company's own app-icon colours (tile, and one-colour parts on
// it), kept for reference; nothing draws a tile now.
const BRANDS = Object.fromEntries(Object.entries({
  openai: { name: "OpenAI", svg: openaiSvg, bg: "#000000", fg: "#ffffff" },
  anthropic: { name: "Anthropic", svg: anthropicSvg, bg: "#F0EEE6", fg: "#191919" },
  claude: { name: "Claude", svg: claudeSvg, bg: "#F0EEE6" },
  google: { name: "Google", svg: googleSvg, bg: "#ffffff" },
  gemini: { name: "Gemini", svg: geminiSvg, bg: "#ffffff" },
  gemma: { name: "Gemma", svg: gemmaSvg, bg: "#ffffff" },
  meta: { name: "Meta", svg: metaSvg, bg: "#ffffff" },
  muse: { name: "Muse", svg: museSvg, bg: "#ffffff" },
  deepseek: { name: "DeepSeek", svg: deepseekSvg, bg: "#ffffff" },
  mistral: { name: "Mistral AI", svg: mistralSvg, bg: "#ffffff" },
  // Qwen's blue is too dark on a dark tile, so its one-colour logo is tinted.
  qwen: { name: "Qwen", svg: qwenSvg, bg: "#ffffff", fg: "#082DFF", mark: "#3D63FF" },
  kimi: { name: "Kimi", svg: kimiSvg, bg: "#ffffff", fg: "#000000" },
  groq: { name: "Groq", svg: groqSvg, bg: "#F55036", fg: "#ffffff", mark: "#F55036" },
  openrouter: { name: "OpenRouter", svg: openrouterSvg, bg: "#6566F1", fg: "#ffffff", mark: "#6566F1" },
  together: { name: "Together AI", svg: togetherSvg, bg: "#ffffff" },
  cohere: { name: "Cohere", svg: cohereSvg, bg: "#ffffff" },
  xai: { name: "xAI", svg: xaiSvg, bg: "#000000", fg: "#ffffff" },
  grok: { name: "Grok", svg: grokSvg, bg: "#000000", fg: "#ffffff" },
  liquid: { name: "Liquid AI", svg: liquidSvg, bg: "#000000", fg: "#ffffff" },
  ollama: { name: "Ollama", svg: ollamaSvg, bg: "#ffffff", fg: "#000000" },
  huggingface: { name: "Hugging Face", svg: huggingfaceSvg, bg: "#ffffff" },
  microsoft: { name: "Microsoft", svg: microsoftSvg, bg: "#ffffff" },
  nvidia: { name: "NVIDIA", svg: nvidiaSvg, bg: "#ffffff" },
  zhipu: { name: "Zhipu AI", svg: zhipuSvg, bg: "#ffffff" },
  minimax: { name: "MiniMax", svg: minimaxSvg, bg: "#ffffff" },
  perplexity: { name: "Perplexity", svg: perplexitySvg, bg: "#ffffff" },
}).map(([id, brand]) => [id, Object.freeze({ id, ...brand })]));

// Model families, matched against a model's ID and name. A model shows its
// maker's logo (GPT-OSS on Groq shows OpenAI); the host is named beside it.
const FAMILIES = [
  ["claude", /claude|\b(opus|sonnet|haiku|fable)\b/],
  ["openai", /\bgpt|chatgpt|codex|openai|\bo[1-9](-|\b)|dall-?e|whisper/],
  ["gemma", /gemma/],
  ["gemini", /gemini/],
  ["muse", /\bmuse\b/],
  ["meta", /llama|\bmeta\b/],
  ["deepseek", /deepseek/],
  ["mistral", /mistral|mixtral|codestral|ministral|magistral|devstral|pixtral|voxtral/],
  ["qwen", /qwen|qwq/],
  ["kimi", /kimi|moonshot/],
  ["grok", /grok/],
  ["cohere", /cohere|\bcommand-?[ar]\b|\baya\b/],
  ["liquid", /\blfm|liquid/],
  ["microsoft", /\bphi-?\d/],
  ["nvidia", /nemotron/],
  ["zhipu", /\bglm|zhipu/],
  ["minimax", /minimax/],
  ["perplexity", /perplexity|\bsonar\b/],
];

const PROVIDER_BRANDS = {
  openai: "openai", codex: "openai", chatgpt: "openai",
  anthropic: "anthropic", claude: "claude",
  google: "google", gemini: "gemini", vertex: "google",
  meta: "meta", muse: "muse",
  groq: "groq", deepseek: "deepseek", mistral: "mistral", openrouter: "openrouter",
  qwen: "qwen", dashscope: "qwen", "remote-qwen": "qwen",
  kimi: "kimi", moonshot: "kimi",
  together: "together", cohere: "cohere", xai: "xai",
  ollama: "ollama", huggingface: "huggingface", liquid: "liquid",
  nvidia: "nvidia", perplexity: "perplexity", zhipu: "zhipu", minimax: "minimax",
};

const PROVIDER_NAMES = {
  openai: "OpenAI", anthropic: "Anthropic", google: "Google", meta: "Meta", groq: "Groq",
  deepseek: "DeepSeek", mistral: "Mistral AI", openrouter: "OpenRouter", qwen: "Qwen", kimi: "Kimi",
  together: "Together AI", cohere: "Cohere", xai: "xAI", ollama: "Ollama", custom: "Custom endpoint",
  "remote-qwen": "Kaggle", codex: "ChatGPT", claude: "Claude", muse: "Muse",
};

const RUNTIME_BRANDS = { codex: "openai", claude: "claude", muse: "muse", kimi: "kimi" };

export const brandById = id => BRANDS[id] || null;

export function providerBrand(provider) {
  return brandById(PROVIDER_BRANDS[String(provider || "").toLowerCase()]);
}

// Accepts a model object from /models or a subscription catalog, or a name.
export function modelBrand(model, provider) {
  const text = (typeof model === "string" ? model
    : [model?.id, model?.model, model?.display_name, model?.displayName, model?.name].filter(Boolean).join(" ")).toLowerCase();
  for (const [id, pattern] of FAMILIES) if (pattern.test(text)) return BRANDS[id];
  return providerBrand(provider ?? (typeof model === "object" ? model?.provider : null));
}

export const runtimeBrand = runtime => brandById(RUNTIME_BRANDS[runtime]);

export const providerName = provider => PROVIDER_NAMES[String(provider || "").toLowerCase()] || provider || "";

// Inline SVG ids are shared by the whole page. Give each copy its own, so a
// gradient still resolves when the same logo appears twice or one is hidden.
export function brandSvg(svg, suffix) {
  const clean = svg.replace(/<title>[^<]*<\/title>/, "");
  if (!clean.includes('id="')) return clean;
  return clean
    .replace(/id="([^"]+)"/g, `id="$1-${suffix}"`)
    .replace(/url\(#([^)]+)\)/g, `url(#$1-${suffix})`)
    .replace(/href="#([^"]+)"/g, `href="#$1-${suffix}"`);
}
