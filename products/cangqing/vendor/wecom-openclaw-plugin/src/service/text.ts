/** 按 UTF-8 字节数切分文本，保证多字节字符不被截断 */
export function splitTextByBytes(text: string, maxBytes = 2048): string[] {
  if (!text) return [];
  const chunks: string[] = [];
  let current = "";
  let currentBytes = 0;
  for (const char of Array.from(text)) {
    const charBytes = Buffer.byteLength(char, "utf8");
    if (currentBytes + charBytes > maxBytes && current) {
      chunks.push(current);
      current = "";
      currentBytes = 0;
    }
    current += char;
    currentBytes += charBytes;
  }
  if (current) chunks.push(current);
  return chunks;
}
