import { describe, expect, it } from "vitest";
import { formatDelta, formatValue, winnerLabel, winnerTone } from "./format";

describe("comparison card formatting", () => {
  it("측정되지 않은 값은 0이 아니라 N/A다", () => {
    expect(formatValue(null, "ratio")).toBe("N/A");
    expect(formatValue(undefined, "ms")).toBe("N/A");
    expect(formatValue(Number.NaN, "usd")).toBe("N/A");
    expect(formatDelta(null, "ratio")).toBe("—");
  });

  it("비율·지연·비용·원 표기를 맞춘다", () => {
    expect(formatValue(0.9583333333333334, "ratio")).toBe("95.83%");
    expect(formatValue(0.13, "ms")).toBe("0.13 ms");
    expect(formatValue(0.032, "usd")).toBe("$0.0320");
    expect(formatValue(12.5, "usd")).toBe("$12.50");
    expect(formatValue(1234, "krw")).toBe("1,234원");
    expect(formatValue(5.0, "mixed", "USD")).toBe("$5.00");
    expect(formatValue(0.0, "mixed", "KRW")).toBe("0원");
  });

  it("델타는 B−A 부호와 단위를 붙이고 0 근처는 부호를 뺀다", () => {
    expect(formatDelta(-0.041666666666666664, "ratio")).toBe("-4.17pp");
    expect(formatDelta(0.12, "ratio")).toBe("+12.00pp");
    expect(formatDelta(0.00001, "ratio")).toBe("0.00pp");
    expect(formatDelta(8.03, "ms")).toBe("+8.03 ms");
    expect(formatDelta(-500, "ms")).toBe("-500.00 ms");
    expect(formatDelta(0.032, "usd")).toBe("+0.0320 USD");
    expect(formatDelta(0.0, "usd")).toBe("0.0000 USD");
    expect(formatDelta(-120, "krw")).toBe("-120원");
  });

  it("우세 표기: A·B·동률·측정 안 됨", () => {
    expect(winnerLabel("A")).toBe("A");
    expect(winnerLabel("B")).toBe("B");
    expect(winnerLabel("tie")).toBe("동률");
    expect(winnerLabel(null)).toBe("—");
    expect(winnerTone("A")).toBe("ok");
    expect(winnerTone("tie")).toBe("neutral");
    expect(winnerTone(null)).toBe("neutral");
  });
});
