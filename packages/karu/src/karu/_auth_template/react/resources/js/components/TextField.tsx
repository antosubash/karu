import type { ComponentProps } from "react";
import { useId } from "react";
import { useI18n } from "../hooks/useI18n";
import { useTimeZone } from "./DateTime";

type TextFieldProps = ComponentProps<"input"> & {
  label: string;
  /** What `form.errors` has for this field. */
  errors?: string[];
};

/** An input with its label, and its errors where screen readers find them. */
export function TextField({ label, errors, ...input }: TextFieldProps) {
  const id = useId();
  const zoneId = useId();
  const { _ } = useI18n();
  const timeZone = useTimeZone();
  const invalid = Boolean(errors?.length);
  // What someone types is read in APP_TIMEZONE, so the field says which zone that is.
  const zone = input.type === "datetime-local" ? timeZone : undefined;
  const describedBy = [zone && zoneId, invalid && id].filter(Boolean).join(" ");
  return (
    <>
      <label>
        {label}
        <input
          {...input}
          aria-invalid={invalid || undefined}
          aria-describedby={describedBy || undefined}
        />
      </label>
      {zone && (
        <p id={zoneId} className="text-sm text-ink-muted">
          {_("Time in {zone}", { zone })}
        </p>
      )}
      {invalid && (
        <p id={id} role="alert">
          {errors?.join(" ")}
        </p>
      )}
    </>
  );
}
