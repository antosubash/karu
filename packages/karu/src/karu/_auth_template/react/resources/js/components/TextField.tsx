import type { ComponentProps } from "react";
import { useId, useState } from "react";
import { useI18n } from "../hooks/useI18n";
import { useTimeZone } from "./DateTime";

type TextFieldProps = ComponentProps<"input"> & {
  label: string;
  /** What to know before typing. */
  hint?: string;
  /** What `form.errors` has for this field. */
  errors?: string[];
};

// A password that is shown is text, which a phone would correct and check for spelling.
const AS_TYPED = { autoCapitalize: "off", autoCorrect: "off", spellCheck: false };

/** An input with its label, and its errors where screen readers find them. A password can be shown. */
export function TextField({ label, hint, errors, type, ...input }: TextFieldProps) {
  const id = useId();
  const { _ } = useI18n();
  const timeZone = useTimeZone();
  const [shown, setShown] = useState(false);
  const invalid = Boolean(errors?.length);
  // What someone types is read in APP_TIMEZONE, so the field says which zone that is.
  const zone = type === "datetime-local" ? timeZone : undefined;
  const inputId = input.id ?? `${id}input`;
  const describedBy = [hint && `${id}hint`, zone && `${id}zone`, invalid && `${id}error`]
    .filter(Boolean)
    .join(" ");
  return (
    <>
      <label htmlFor={inputId}>{label}</label>
      <div
        className={
          type === "password"
            ? "relative [&>input]:pe-13 [&>input::-ms-reveal]:hidden"
            : undefined
        }
      >
        <input
          {...(type === "password" && AS_TYPED)}
          {...input}
          id={inputId}
          type={shown ? "text" : type}
          aria-invalid={invalid || undefined}
          aria-describedby={describedBy || undefined}
        />
        {type === "password" && (
          <button
            type="button"
            aria-label={_("Show password")}
            aria-pressed={shown}
            aria-controls={inputId}
            onClick={() => setShown(!shown)}
            className="absolute end-0.5 top-1/2 grid size-11 -translate-y-1/2 cursor-pointer place-items-center rounded-lg text-ink-muted hover:text-ink aria-pressed:text-accent"
          >
            <svg
              aria-hidden="true"
              viewBox="0 0 24 24"
              className="size-5 fill-none stroke-current stroke-[1.8]"
            >
              <path d="M2.5 12S6 5.5 12 5.5 21.5 12 21.5 12 18 18.5 12 18.5 2.5 12 2.5 12z" />
              <circle cx="12" cy="12" r="2.8" />
              {shown && <path d="M4 4l16 16" />}
            </svg>
          </button>
        )}
      </div>
      {hint && (
        <p id={`${id}hint`} className="mt-1.5 text-sm text-ink-muted">
          {hint}
        </p>
      )}
      {zone && (
        <p id={`${id}zone`} className="text-sm text-ink-muted">
          {_("Time in {zone}", { zone })}
        </p>
      )}
      {invalid && (
        <p id={`${id}error`} role="alert">
          {errors?.join(" ")}
        </p>
      )}
    </>
  );
}
