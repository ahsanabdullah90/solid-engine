import { Fragment } from "react";

// Hebrew, Arabic (which Urdu is written in) and their presentation forms.
const RIGHT_TO_LEFT = /[\u0590-\u08FF\uFB1D-\uFDFF\uFE70-\uFEFF]/;

// A file ending such as ".txt" stays at the end of the name, outside the part that may turn around.
function Part({ value }: { value: string }) {
  const ending = /\.[A-Za-z0-9]{1,8}$/.exec(value)?.[0] ?? "";
  return (
    <>
      <bdi>{value.slice(0, value.length - ending.length)}</bdi>
      {ending}
    </>
  );
}

/**
 * A path or file name as it is written, also with Urdu or Arabic parts: each part keeps its own
 * direction, so the separators and the order of the folders do not jump about.
 */
export default function PathText({ value }: { value: string | null | undefined }) {
  const text = value ?? "";
  if (!RIGHT_TO_LEFT.test(text)) return <>{text}</>;
  return (
    <>
      {text.split(/([\\/])/).map((part, i) =>
        part === "/" || part === "\\" ? <Fragment key={i}>{part}</Fragment> : part ? <Part key={i} value={part} /> : null
      )}
    </>
  );
}
