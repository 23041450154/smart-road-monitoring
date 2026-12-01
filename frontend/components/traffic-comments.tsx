"use client";

import Link from "next/link";
import { MessageSquare, Send, ShieldCheck, Trash2, User as UserIcon } from "lucide-react";
import { type FormEvent, useEffect, useState } from "react";
import useSWR from "swr";
import { fetcher, mutateApi } from "@/lib/api";
import { useAuth } from "@/lib/auth-context";
import type { CommentConditionTag, CommentItem } from "@/lib/types";
import { cleanCameraName, cn, dateTime } from "@/lib/utils";

interface CameraOption {
  id: number;
  name: string;
  road_name: string;
}

interface TrafficCommentsProps {
  cameraId?: number;
  cameraName?: string;
  cameras?: CameraOption[];
  compact?: boolean;
  embedded?: boolean;
}

const CONDITION_TAGS: Array<{ value: CommentConditionTag; label: string; badgeClass: string }> = [
  { value: "LANCAR", label: "Lancar", badgeClass: "bg-emerald-50 text-emerald-700 border-emerald-200" },
  { value: "PADAT", label: "Padat", badgeClass: "bg-amber-50 text-amber-800 border-amber-200" },
  { value: "MACET", label: "Macet", badgeClass: "bg-rose-50 text-rose-700 border-rose-200" },
  { value: "INSIDEN", label: "Insiden", badgeClass: "bg-orange-50 text-orange-800 border-orange-200" },
  { value: "BANJIR", label: "Genangan/Banjir", badgeClass: "bg-sky-50 text-sky-800 border-sky-200" },
];

const GUEST_NAME_KEY = "smartroad_guest_name";

function initials(name: string): string {
  const parts = name.trim().split(/\s+/).filter(Boolean);
  if (parts.length === 0) return "?";
  if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
  return `${parts[0][0]}${parts[1][0]}`.toUpperCase();
}

export function TrafficComments({
  cameraId,
  cameraName,
  cameras,
  compact = false,
  embedded = false,
}: TrafficCommentsProps) {
  const { user } = useAuth();
  const [guestName, setGuestName] = useState("");
  const [selectedCameraId, setSelectedCameraId] = useState<string>(
    cameraId !== undefined ? String(cameraId) : ""
  );
  const [conditionTag, setConditionTag] = useState<CommentConditionTag | null>(null);
  const [content, setContent] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [deletingId, setDeletingId] = useState<number | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  useEffect(() => {
    if (typeof window === "undefined") return;
    try {
      const saved = localStorage.getItem(GUEST_NAME_KEY);
      if (saved) {
        queueMicrotask(() => setGuestName(saved));
      }
    } catch {
      // ignore storage errors
    }
  }, []);

  const endpoint =
    cameraId !== undefined
      ? `/api/comments?camera_id=${cameraId}&limit=40`
      : "/api/comments?limit=15";

  const {
    data: comments,
    error: loadError,
    mutate,
  } = useSWR<CommentItem[]>(endpoint, fetcher, { refreshInterval: 15_000 });

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setErrorMsg(null);

    const trimmedContent = content.trim();
    if (trimmedContent.length < 2) {
      setErrorMsg("Komentar minimal 2 karakter.");
      return;
    }

    const trimmedGuest = guestName.trim();
    if (!user && trimmedGuest.length < 2) {
      setErrorMsg("Nama Anda wajib diisi (minimal 2 karakter).");
      return;
    }

    const targetCameraId =
      cameraId !== undefined
        ? cameraId
        : selectedCameraId
        ? Number(selectedCameraId)
        : null;

    setSubmitting(true);
    try {
      const created = await mutateApi<CommentItem>("/api/comments", "POST", {
        camera_id: targetCameraId,
        author_name: user ? undefined : trimmedGuest,
        content: trimmedContent,
        condition_tag: conditionTag,
      });
      if (!user && typeof window !== "undefined") {
        try {
          localStorage.setItem(GUEST_NAME_KEY, trimmedGuest);
        } catch {
          // ignore
        }
      }
      setContent("");
      setConditionTag(null);
      await mutate((prev) => [created, ...(prev ?? [])], { revalidate: true });
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Gagal mengirim komentar.");
    } finally {
      setSubmitting(false);
    }
  }

  async function handleDelete(commentId: number) {
    setDeletingId(commentId);
    setErrorMsg(null);
    try {
      await mutateApi<void>(`/api/comments/${commentId}`, "DELETE");
      await mutate((prev) => (prev ?? []).filter((item) => item.id !== commentId), {
        revalidate: true,
      });
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Gagal menghapus komentar.");
    } finally {
      setDeletingId(null);
    }
  }

  return (
    <section
      className={
        embedded
          ? "border-t border-slate-200 p-4 space-y-3"
          : "rounded-xl border border-zinc-200 bg-white p-4 sm:p-5 shadow-xs space-y-4"
      }
    >
      <div
        className={cn(
          "flex items-center justify-between gap-2",
          embedded ? "pb-1" : "flex-col sm:flex-row sm:items-center border-b border-zinc-100 pb-3"
        )}
      >
        <div className="flex items-center gap-2 min-w-0">
          {!embedded && (
            <span className="grid size-8 shrink-0 place-items-center rounded-lg bg-emerald-50 text-emerald-700 border border-emerald-200/70">
              <MessageSquare size={15} aria-hidden="true" />
            </span>
          )}
          <div className="min-w-0">
            <h2
              className={cn(
                "font-semibold tracking-tight text-zinc-900",
                embedded ? "text-xs flex items-center gap-1.5" : "text-sm sm:text-base"
              )}
            >
              {embedded && <MessageSquare size={13} className="text-emerald-700 shrink-0" aria-hidden="true" />}
              <span className="truncate">
                {embedded
                  ? "Komentar Warga"
                  : cameraId !== undefined
                  ? `Laporan & Komentar Warga — ${cleanCameraName(cameraName ?? "") || "Lokasi CCTV"}`
                  : "Laporan & Komentar Warga Terbaru"}
              </span>
            </h2>
            {!embedded && (
              <p className="text-xs text-slate-600">
                {cameraId !== undefined
                  ? "Bagikan kondisi lalu lintas aktual di titik ini untuk membantu pengendara lain."
                  : "Pantauan dan komentar langsung dari pengguna di ruas jalan Kota Palembang."}
              </p>
            )}
          </div>
        </div>

        <span className="inline-flex items-center gap-1 shrink-0 rounded-full border border-zinc-200 bg-zinc-50 px-2 py-0.5 text-[11px] font-medium text-slate-700">
          <span>{comments?.length ?? 0}</span>
          {!embedded && <span>komentar</span>}
        </span>
      </div>

      {/* Form Komentar */}
      <form
        onSubmit={handleSubmit}
        className={cn(
          "rounded-lg border border-zinc-200/80 bg-zinc-50/70",
          embedded ? "p-2.5 space-y-2" : "p-3.5 space-y-3"
        )}
      >
        <div className="flex flex-col sm:flex-row sm:items-center gap-2.5">
          {user ? (
            <div className="inline-flex items-center gap-1.5 rounded-md border border-emerald-200 bg-emerald-50 px-2.5 py-1.5 text-xs text-emerald-900">
              <UserIcon size={13} aria-hidden="true" />
              <span>
                Berkomentar sebagai <b>{user.name}</b>
              </span>
            </div>
          ) : (
            <div className="flex-1 sm:max-w-xs">
              <label htmlFor={`guest-name-${cameraId ?? "city"}`} className="sr-only">
                Nama Anda
              </label>
              <input
                id={`guest-name-${cameraId ?? "city"}`}
                type="text"
                value={guestName}
                onChange={(e) => setGuestName(e.target.value)}
                placeholder="Nama Anda (Tamu)"
                maxLength={80}
                required
                className="w-full rounded-md border border-zinc-300 bg-white px-3 py-1.5 text-xs text-slate-900 placeholder:text-slate-400 focus:border-emerald-600 focus:outline-none"
              />
            </div>
          )}

          {cameraId === undefined && cameras && cameras.length > 0 && (
            <div className="flex-1 sm:max-w-sm">
              <label htmlFor="comment-camera-select" className="sr-only">
                Lokasi CCTV
              </label>
              <select
                id="comment-camera-select"
                value={selectedCameraId}
                onChange={(e) => setSelectedCameraId(e.target.value)}
                className="w-full rounded-md border border-zinc-300 bg-white px-2.5 py-1.5 text-xs text-slate-800 focus:border-emerald-600 focus:outline-none"
              >
                <option value="">Umum (Kota Palembang)</option>
                {cameras.map((cam) => (
                  <option key={cam.id} value={cam.id}>
                    {cleanCameraName(cam.name)} — {cam.road_name}
                  </option>
                ))}
              </select>
            </div>
          )}
        </div>

        {/* Tag Kondisi Opsional */}
        <div className="flex flex-wrap items-center gap-1">
          {!embedded && (
            <span className="text-[11px] font-medium text-slate-600 mr-1">Kondisi (opsional):</span>
          )}
          {CONDITION_TAGS.map((tag) => {
            const active = conditionTag === tag.value;
            return (
              <button
                key={tag.value}
                type="button"
                onClick={() => setConditionTag(active ? null : tag.value)}
                className={cn(
                  "rounded-full border font-medium transition cursor-pointer",
                  embedded ? "px-2 py-0.5 text-[10px]" : "px-2.5 py-0.5 text-[11px]",
                  active
                    ? cn(tag.badgeClass, "ring-1 ring-offset-1 ring-zinc-400")
                    : "border-zinc-200 bg-white text-slate-600 hover:bg-zinc-100"
                )}
              >
                {tag.label}
              </button>
            );
          })}
        </div>

        <div>
          <label htmlFor={`comment-body-${cameraId ?? "city"}`} className="sr-only">
            Tulis komentar atau kondisi jalan
          </label>
          <textarea
            id={`comment-body-${cameraId ?? "city"}`}
            value={content}
            onChange={(e) => setContent(e.target.value)}
            placeholder="Tulis kondisi jalan di titik ini..."
            rows={embedded || compact ? 2 : 3}
            maxLength={600}
            required
            className="w-full rounded-md border border-zinc-300 bg-white px-2.5 py-1.5 text-xs text-slate-900 placeholder:text-slate-400 focus:border-emerald-600 focus:outline-none resize-y"
          />
        </div>

        {errorMsg && (
          <p className="text-xs font-medium text-rose-700" role="alert">
            {errorMsg}
          </p>
        )}

        <div className="flex items-center justify-between gap-2">
          <span className="text-[11px] font-mono text-slate-500">{content.length}/600</span>
          <button
            type="submit"
            disabled={submitting}
            className="inline-flex items-center gap-1.5 rounded-lg bg-[#003087] px-3.5 py-1.5 text-xs font-semibold text-white shadow-2xs hover:bg-[#00246b] transition cursor-pointer disabled:opacity-50"
          >
            <Send size={12} aria-hidden="true" />
            <span>{submitting ? "Mengirim..." : "Kirim Komentar"}</span>
          </button>
        </div>
      </form>

      {/* Daftar Komentar */}
      {loadError ? (
        <p className="text-xs text-rose-700">Gagal memuat komentar warga.</p>
      ) : !comments ? (
        <div className="space-y-2.5">
          {[1, 2].map((n) => (
            <div key={n} className="h-16 rounded-lg bg-zinc-100 animate-pulse" />
          ))}
        </div>
      ) : comments.length === 0 ? (
        <div
          className={cn(
            "rounded-lg border border-dashed border-zinc-200 bg-zinc-50/50 text-center",
            embedded ? "py-4 px-2" : "py-6"
          )}
        >
          <p className="text-xs font-medium text-slate-700">Belum ada komentar untuk saat ini.</p>
          <p className="text-[11px] text-slate-500 mt-0.5">
            Jadilah yang pertama melaporkan kondisi lalu lintas di sini.
          </p>
        </div>
      ) : (
        <ul
          className={cn(
            "space-y-2",
            embedded ? "max-h-56 overflow-y-auto pr-1" : compact && "max-h-96 overflow-y-auto pr-1"
          )}
        >
          {comments.map((item) => {
            const tagMeta = CONDITION_TAGS.find((t) => t.value === item.condition_tag);
            const canDelete = Boolean(
              user && (user.role === "admin" || (item.user_id !== null && user.id === item.user_id))
            );

            return (
              <li
                key={item.id}
                className="rounded-lg border border-zinc-200/80 bg-white p-3 transition hover:border-zinc-300"
              >
                <div className="flex items-start justify-between gap-2">
                  <div className="flex items-center gap-2.5 min-w-0">
                    <span
                      className={cn(
                        "grid size-7 shrink-0 place-items-center rounded-full text-[11px] font-bold",
                        item.is_verified_user
                          ? "bg-emerald-100 text-emerald-800"
                          : "bg-zinc-100 text-zinc-700"
                      )}
                    >
                      {initials(item.author_name)}
                    </span>
                    <div className="min-w-0">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="text-xs font-semibold text-zinc-900 truncate">
                          {item.author_name}
                        </span>
                        {item.author_role === "admin" ? (
                          <span className="inline-flex items-center gap-0.5 rounded bg-blue-50 px-1.5 py-0.5 text-[10px] font-semibold text-blue-700 border border-blue-200">
                            <ShieldCheck size={10} aria-hidden="true" />
                            Admin
                          </span>
                        ) : item.is_verified_user ? (
                          <span className="rounded bg-emerald-50 px-1.5 py-0.5 text-[10px] font-medium text-emerald-700 border border-emerald-200">
                            Pengguna
                          </span>
                        ) : (
                          <span className="rounded bg-zinc-100 px-1.5 py-0.5 text-[10px] font-medium text-zinc-600">
                            Tamu
                          </span>
                        )}
                        {tagMeta && (
                          <span
                            className={cn(
                              "rounded-full border px-2 py-0.5 text-[10px] font-semibold",
                              tagMeta.badgeClass
                            )}
                          >
                            {tagMeta.label}
                          </span>
                        )}
                      </div>
                      <p className="text-[11px] text-slate-500">{dateTime(item.created_at)}</p>
                    </div>
                  </div>

                  <div className="flex items-center gap-2 shrink-0">
                    {cameraId === undefined && item.camera_id !== null && item.camera_name && (
                      <Link
                        href={`/cctv/${item.camera_id}`}
                        className="rounded-md border border-zinc-200 bg-zinc-50 px-2 py-0.5 text-[11px] font-medium text-slate-700 hover:bg-zinc-100 hover:text-slate-900 transition"
                      >
                        {cleanCameraName(item.camera_name)}
                      </Link>
                    )}
                    {canDelete && (
                      <button
                        type="button"
                        onClick={() => handleDelete(item.id)}
                        disabled={deletingId === item.id}
                        title="Hapus komentar"
                        aria-label="Hapus komentar"
                        className="rounded p-1 text-slate-400 hover:bg-rose-50 hover:text-rose-600 transition cursor-pointer disabled:opacity-40"
                      >
                        <Trash2 size={13} aria-hidden="true" />
                      </button>
                    )}
                  </div>
                </div>

                <p className="mt-2 pl-9.5 text-xs sm:text-[13px] leading-relaxed text-slate-800 whitespace-pre-wrap break-words">
                  {item.content}
                </p>
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}
