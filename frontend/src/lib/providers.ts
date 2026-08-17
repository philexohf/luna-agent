/** Provider 官方显示名（v2.16）：界面展示用，避免裸显示小写 slug。 */

const PROVIDER_NAMES: Record<string, string> = {
  deepseek: 'DeepSeek',
  kimi: 'Kimi',
  qwen: '通义千问 Qwen',
  glm: '智谱 GLM',
  minimax: 'MiniMax',
  openai: 'OpenAI',
  openrouter: 'OpenRouter',
  anthropic: 'Anthropic',
  google: 'Google',
  gemini: 'Gemini',
  ollama: 'Ollama',
  together: 'Together AI',
  xai: 'xAI',
  zai: '阶跃星辰',
  deepseekflash: 'DeepSeek',
}

export function providerDisplayName(id: string): string {
  return PROVIDER_NAMES[id] || id
}
