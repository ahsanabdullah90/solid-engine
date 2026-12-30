import { render } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import PathText from "../components/PathText";

describe("PathText", () => {
  it("leaves a Latin path as one piece of text", () => {
    const { container } = render(<PathText value="D:\Work\report.pdf" />);
    expect(container.innerHTML).toBe("D:\\Work\\report.pdf");
  });

  it("gives each part of a mixed Urdu path its own direction", () => {
    const value = "D:\\دفتر\\report.pdf";
    const { container } = render(<PathText value={value} />);
    expect(container.textContent).toBe(value);
    expect([...container.querySelectorAll("bdi")].map((b) => b.textContent)).toEqual(["D:", "دفتر", "report"]);
  });
});
