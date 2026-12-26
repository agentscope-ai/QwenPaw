const fontSize = 13;
const lineHeight = 1.65;
export const sourceLineHeight = fontSize * lineHeight;

export const sourceStyle = {
  background: "transparent",
  borderRadius: 0,
  fontSize: `${fontSize}px`,
  lineHeight: String(lineHeight),
  margin: 0,
  padding: "18px 20px",
} as const;
