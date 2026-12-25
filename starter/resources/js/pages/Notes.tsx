import type { FormEvent } from "react";
import { Head, Link, useForm, usePage } from "@inertiajs/react";
import { useI18n } from "../hooks/useI18n";

type NoteItem = {
  id: number;
  title: string;
  body: string | null;
  created_at?: string | null;
};

type NotesProps = {
  notes: NoteItem[];
};

export default function Notes({ notes }: NotesProps) {
  const { _, ngettext } = useI18n();
  const { flash } = usePage();
  const flashStatus = typeof flash.status === "string" ? flash.status : null;
  const form = useForm({ title: "", body: "" });
  const titleError = form.errors.title?.[0];
  const bodyError = form.errors.body?.[0];

  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    form.post("/notes", {
      preserveScroll: true,
      onSuccess: () => form.reset(),
    });
  }

  return (
    <>
      <Head title={`${_("Notes")} — Karu`} />
      <main className="mx-auto min-h-screen max-w-3xl px-6 py-12">
        <div className="mb-8 flex items-center justify-between gap-4">
          <div>
            <Link
              href="/"
              className="text-xs font-medium tracking-wide text-emerald-700 dark:text-emerald-400 hover:text-emerald-800 dark:hover:text-emerald-300"
            >
              <span aria-hidden="true" className="inline-block rtl:rotate-180">←</span>{" "}
              {_("Back to Welcome")}
            </Link>
            <h1 className="mt-2 text-3xl font-semibold tracking-tight text-slate-900 dark:text-white">
              {_("Notes")}
            </h1>
          </div>
          <span className="rounded-full border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-900 px-3 py-1 text-xs font-medium text-slate-700 dark:text-slate-300">
            {ngettext("{n} note", "{n} notes", notes.length)}
          </span>
        </div>

        {flashStatus ? (
          <div
            role="status"
            className="mb-6 rounded-2xl border border-emerald-500/40 bg-emerald-500/10 px-4 py-3 text-sm font-medium text-emerald-800 dark:text-emerald-200"
          >
            {flashStatus}
          </div>
        ) : null}

        <section className="rounded-3xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900/70 p-6 shadow-xl">
          <h2 className="text-base font-semibold text-slate-900 dark:text-white">{_("Create a note")}</h2>
          <form onSubmit={handleSubmit} className="mt-4 space-y-4">
            <div>
              <label
                htmlFor="note-title"
                className="block text-sm font-medium text-slate-700 dark:text-slate-300"
              >
                {_("Title")}
              </label>
              <input
                id="note-title"
                name="title"
                dir="auto"
                type="text"
                value={form.data.title}
                onChange={(e) => form.setData("title", e.target.value)}
                placeholder={_("Ship Karu Inertia v3 starter")}
                className="mt-1.5 w-full rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-950 px-3.5 py-2.5 text-sm text-slate-900 dark:text-white placeholder-slate-500 focus:border-emerald-400 focus:outline-none focus:ring-2 focus:ring-emerald-500/20"
              />
              {titleError ? (
                <p className="mt-1.5 text-xs font-medium text-rose-600 dark:text-rose-400">
                  {titleError}
                </p>
              ) : null}
            </div>

            <div>
              <label
                htmlFor="note-body"
                className="block text-sm font-medium text-slate-700 dark:text-slate-300"
              >
                {_("Body")}
              </label>
              <textarea
                id="note-body"
                name="body"
                dir="auto"
                rows={3}
                value={form.data.body}
                onChange={(e) => form.setData("body", e.target.value)}
                placeholder={_("Optional details...")}
                className="mt-1.5 w-full rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-950 px-3.5 py-2.5 text-sm text-slate-900 dark:text-white placeholder-slate-500 focus:border-emerald-400 focus:outline-none focus:ring-2 focus:ring-emerald-500/20"
              />
              {bodyError ? (
                <p className="mt-1.5 text-xs font-medium text-rose-600 dark:text-rose-400">
                  {bodyError}
                </p>
              ) : null}
            </div>

            <div className="flex justify-end">
              <button
                type="submit"
                disabled={form.processing}
                className="inline-flex items-center rounded-xl bg-emerald-500 px-5 py-2.5 text-sm font-semibold text-slate-950 transition hover:bg-emerald-400 disabled:cursor-not-allowed disabled:opacity-60"
              >
                {form.processing ? _("Saving...") : _("Save note")}
              </button>
            </div>
          </form>
        </section>

        <section className="mt-8 space-y-3">
          {notes.length === 0 ? (
            <div className="rounded-2xl border border-dashed border-slate-200 dark:border-slate-800 p-8 text-center text-sm text-slate-600 dark:text-slate-400">
              {_("No notes yet. Create your first note above.")}
            </div>
          ) : (
            notes.map((note) => (
              <article
                key={note.id}
                className="rounded-2xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900/60 p-5"
              >
                <div className="flex items-start justify-between gap-4">
                  <h3 dir="auto" className="text-base font-semibold text-slate-900 dark:text-white">
                    {note.title}
                  </h3>
                  <span className="shrink-0 text-xs text-slate-500">
                    #{note.id}
                  </span>
                </div>
                {note.body ? (
                  <p dir="auto" className="mt-2 whitespace-pre-wrap text-sm leading-relaxed text-slate-700 dark:text-slate-300">
                    {note.body}
                  </p>
                ) : null}
              </article>
            ))
          )}
        </section>
      </main>
    </>
  );
}
