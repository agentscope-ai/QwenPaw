import { useEffect, useState, type RefObject } from "react";

export function useScrollEdges(
  viewport: RefObject<HTMLElement>,
  content: RefObject<HTMLElement>,
) {
  const [edges, setEdges] = useState("");
  useEffect(() => {
    const area = viewport.current;
    const grid = content.current;
    if (!area || !grid) return;
    const measure = () => {
      const distance = area.scrollWidth - area.clientWidth;
      const offset = Math.abs(area.scrollLeft);
      const start = offset > 1;
      const end = offset < distance - 1;
      setEdges(
        distance <= 1 ? "" : start && end ? "both" : start ? "start" : "end",
      );
    };
    measure();
    // Both the message pane and its content can resize as a reply streams.
    const observer = new ResizeObserver(measure);
    observer.observe(area);
    observer.observe(grid);
    area.addEventListener("scroll", measure, { passive: true });
    return () => {
      observer.disconnect();
      area.removeEventListener("scroll", measure);
    };
  }, [viewport, content]);
  return edges;
}
