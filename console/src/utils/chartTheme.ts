/** Canvas text inherits G2 opacity separately from its fill color. */
export function chartTheme(dark: boolean) {
  const ink = dark ? "#dddde3" : "#494953";
  const series = dark
    ? [
        "#ffad66",
        "#8ecbff",
        "#70dfbb",
        "#cca8ff",
        "#ff94ad",
        "#e2ce71",
        "#9adbe0",
        "#c1b4a3",
      ]
    : [
        "#b54c08",
        "#2463ac",
        "#077961",
        "#7646ad",
        "#b34162",
        "#876713",
        "#146e81",
        "#745a47",
      ];
  return {
    series,
    axis: {
      labelFill: ink,
      labelOpacity: 1,
      labelFillOpacity: 1,
      labelFontSize: 12,
    },
    legend: {
      itemLabelFill: ink,
      itemLabelFillOpacity: 1,
      itemLabelFontSize: 12,
    },
    separator: dark ? "#19191c" : "#ffffff",
  };
}
