import type { ComponentProps } from "react";
import { useId } from "react";

type TextFieldProps = ComponentProps<"input"> & {
  label: string;
  /** What `form.errors` has for this field. */
  errors?: string[];
};

/** An input with its label, and its errors where screen readers find them. */
export function TextField({ label, errors, ...input }: TextFieldProps) {
  const id = useId();
  const invalid = Boolean(errors?.length);
  return (
    <>
      <label>
        {label}
        <input
          {...input}
          aria-invalid={invalid || undefined}
          aria-describedby={invalid ? id : undefined}
        />
      </label>
      {invalid && (
        <p id={id} role="alert">
          {errors?.join(" ")}
        </p>
      )}
    </>
  );
}
