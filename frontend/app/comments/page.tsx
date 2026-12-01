"use client";

import Link from "next/link";
import { MessageSquare, Search, ShieldCheck, Trash2, X } from "lucide-react";
import { useMemo, useState } from "react";
import useSWR from "swr";
import { CommentModal } from "@/components/comment-modal";
import { fetcher, mutateApi } from "@/lib/api";
import { useAuth } from "@/lib/auth-context";
import type { Camera, CommentItem } from "@/lib/types";
import { cleanCameraName, cn, dateTime } from "@/lib/utils";

function initials(name: string): string {
  const parts = name.trim().split(/\s+/).filter(Boolean);
  if (parts.length === 0) return "?";
  if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
  return `${parts[0][0]}${parts[1][0]}`.toUpperCase();
}

export default function CommentsPage() {
  const { user } = useAuth();
  const [modalOpen, setModalOpen] = useState(false);
  const [locationFilter, setLocationFilter] = useState<string>("ALL");
  const [query, setQuery] = useState("");
  const [deletingId, setDeletingId] = useState<number | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const { data: comments, error, mutate } = useSWR<CommentItem[]>(
    "/api/comments?limit=100",
    fetcher,
    { refreshInterval: 15_000 }
  );

  const { data: cameras } = useSWR<Camera[]>("/api/cameras", fetcher, {
    revalidateOnFocus: false,
  });

  const filteredComments = useMemo(() => {
    if (!comments) return [];
    let list = comments;

    if (locationFilter === "GENERAL") {
      list = list.filter((c) => c.camera_id === null);
    } else if (locationFilter !== "ALL") {
      const targetId = Number(locationFilter);
      list = list.filter((c) => c.camera_id === targetId);
    }

    const q = query.trim().toLowerCase();
    if (q) {
      list = list.filter((c) => {
        const author = c.author_name.toLowerCase();
        const body = c.content.toLowerCase();
        const cam = (c.camera_name ?? "").toLowerCase();
        const road = (c.road_name ?? "").toLowerCase();
        return author.includes(q) || body.includes(q) || cam.includes(q) || road.includes(q);
      });
    }

    return list;
  }, [comments, locationFilter, query]);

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
    <div className="space-y-4">
      {/* Header Bar */}
      <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between rounded-xl bg-[#003087] px-4 py-3.5 sm:px-5 text-white shadow-xs">
        <div className="flex items-center gap-3 min-w-0">
          <span className="grid size-9 shrink-0 place-items-center rounded-lg bg-white/15 text-white">
            <MessageSquare size={18} aria-hidden="true" />
          </span>
          <div className="min-w-0">
            <h1 className="text-base sm:text-lg font-bold tracking-tight text-white leading-tight truncate">
              Komentar &amp; Masukan Warga
            </h1>
            <p className="text-[11px] sm:text-xs text-blue-100 truncate">
              Terima kasih sudah pakai LAJU Palembang — lihat semua saran &amp; info lalu lintas dari pengguna.
            </p>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2 self-start sm:self-auto">
          <span className="inline-flex items-center rounded-full border border-white/20 bg-white/10 px-3 py-1 text-[11px] font-semibold text-blue-100 tabular">
            {comments?.length ?? 0} Komentar
          </span>
          <button
            type="button"
            onClick={() => setModalOpen(true)}
            className="inline-flex min-h-[36px] items-center gap-1.5 rounded-lg bg-white px-3.5 py-1.5 text-xs font-semibold text-[#003087] shadow-2xs hover:bg-blue-50 transition-colors cursor-pointer"
          >
            <MessageSquare size={14} aria-hidden="true" />
            <span>Beri Masukan</span>
          </button>
        </div>
      </div>

      {/* Filter & Search Bar */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 rounded-xl border border-zinc-200 bg-white p-3.5 shadow-2xs">
        <div className="flex-1 sm:max-w-xs">
          <label htmlFor="comments-location-filter" className="sr-only">
            Filter lokasi
          </label>
          <select
            id="comments-location-filter"
            value={locationFilter}
            onChange={(e) => setLocationFilter(e.target.value)}
            className="h-9 w-full rounded-lg border border-slate-200 bg-white px-3 text-xs text-slate-800 focus:border-[#003087] focus:outline-none"
          >
            <option value="ALL">Semua Lokasi</option>
            <option value="GENERAL">Umum (Kota Palembang)</option>
            {cameras?.map((cam) => (
              <option key={cam.id} value={String(cam.id)}>
                {cleanCameraName(cam.name)} — {cam.road_name}
              </option>
            ))}
          </select>
        </div>

        <div className="relative w-full sm:w-72">
          <div className="pointer-events-none absolute inset-y-0 left-0 flex items-center pl-3 text-slate-500">
            <Search size={14} aria-hidden="true" />
          </div>
          <input
            type="text"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Cari nama, isi komentar, atau ruas jalan..."
            aria-label="Cari komentar"
            className="h-9 w-full rounded-lg border border-slate-200 bg-white py-1.5 pl-8 pr-8 text-xs text-slate-900 placeholder:text-slate-500 focus:border-[#003087] focus:outline-none"
          />
          {query && (
            <button
              type="button"
              onClick={() => setQuery("")}
              aria-label="Hapus pencarian"
              className="absolute inset-y-0 right-0 flex w-8 items-center justify-center text-slate-500 hover:text-slate-900 cursor-pointer"
            >
              <X size={13} aria-hidden="true" />
            </button>
          )}
        </div>
      </div>

      {errorMsg && (
        <p className="text-xs font-medium text-rose-700" role="alert">
          {errorMsg}
        </p>
      )}

      {/* List Komentar */}
      {error ? (
        <div className="rounded-xl border border-rose-200 bg-rose-50 p-4 text-xs text-rose-800">
          Gagal memuat daftar komentar. Silakan coba lagi.
        </div>
      ) : !comments ? (
        <div className="space-y-3">
          {[1, 2, 3].map((n) => (
            <div key={n} className="h-24 rounded-xl bg-white border border-zinc-200 animate-pulse" />
          ))}
        </div>
      ) : filteredComments.length === 0 ? (
        <div className="rounded-xl border border-dashed border-slate-300 bg-white py-12 text-center">
          <p className="text-sm font-semibold text-slate-900">Belum Ada Komentar</p>
          <p className="mt-1 text-xs text-slate-600">
            {query || locationFilter !== "ALL"
              ? "Tidak ada komentar yang cocok dengan filter pencarian."
              : "Jadilah yang pertama berbagi saran atau kondisi jalan."}
          </p>
          <button
            type="button"
            onClick={() => setModalOpen(true)}
            className="mt-4 inline-flex items-center gap-1.5 rounded-lg bg-[#003087] px-3.5 py-2 text-xs font-semibold text-white hover:bg-[#00246b] transition cursor-pointer"
          >
            <MessageSquare size={13} aria-hidden="true" />
            <span>Tulis Komentar Pertama</span>
          </button>
        </div>
      ) : (
        <ul className="space-y-3">
          {filteredComments.map((item) => {
            const canDelete = Boolean(
              user && (user.role === "admin" || (item.user_id !== null && user.id === item.user_id))
            );

            return (
              <li
                key={item.id}
                className="rounded-xl border border-zinc-200 bg-white p-4 shadow-2xs transition hover:border-zinc-300"
              >
                <div className="flex items-start justify-between gap-2">
                  <div className="flex items-center gap-2.5 min-w-0">
                    <span
                      className={cn(
                        "grid size-8 shrink-0 place-items-center rounded-full text-xs font-bold",
                        item.is_verified_user
                          ? "bg-emerald-100 text-emerald-800"
                          : "bg-zinc-100 text-zinc-700"
                      )}
                    >
                      {initials(item.author_name)}
                    </span>
                    <div className="min-w-0">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="text-xs sm:text-sm font-semibold text-zinc-900 truncate">
                          {item.author_name}
                        </span>
                        {item.author_role === "admin" && (
                          <span className="inline-flex items-center gap-0.5 rounded bg-blue-50 px-1.5 py-0.5 text-[10px] font-semibold text-blue-700 border border-blue-200">
                            <ShieldCheck size={10} aria-hidden="true" />
                            Admin
                          </span>
                        )}
                      </div>
                      <p className="text-[11px] text-slate-500">{dateTime(item.created_at)}</p>
                    </div>
                  </div>

                  <div className="flex items-center gap-2 shrink-0">
                    {item.camera_id !== null && item.camera_name ? (
                      <Link
                        href={`/cctv/${item.camera_id}`}
                        className="rounded-md border border-zinc-200 bg-zinc-50 px-2.5 py-1 text-[11px] font-medium text-[#003087] hover:bg-zinc-100 transition"
                      >
                        {cleanCameraName(item.camera_name)}
                      </Link>
                    ) : (
                      <span className="rounded-md border border-zinc-200 bg-zinc-50 px-2.5 py-1 text-[11px] font-medium text-slate-600">
                        Umum
                      </span>
                    )}

                    {canDelete && (
                      <button
                        type="button"
                        onClick={() => handleDelete(item.id)}
                        disabled={deletingId === item.id}
                        title="Hapus komentar"
                        aria-label="Hapus komentar"
                        className="rounded p-1.5 text-slate-400 hover:bg-rose-50 hover:text-rose-600 transition cursor-pointer disabled:opacity-40"
                      >
                        <Trash2 size={14} aria-hidden="true" />
                      </button>
                    )}
                  </div>
                </div>

                <p className="mt-2.5 pl-10.5 text-xs sm:text-sm leading-relaxed text-slate-800 whitespace-pre-wrap break-words">
                  {item.content}
                </p>
              </li>
            );
          })}
        </ul>
      )}

      <CommentModal
        open={modalOpen}
        onClose={() => setModalOpen(false)}
        cameras={cameras?.map((cam) => ({
          id: cam.id,
          name: cam.name,
          road_name: cam.road_name,
        }))}
        onSubmitted={(created) => {
          void mutate((prev) => [created, ...(prev ?? [])], { revalidate: true });
        }}
      />
    </div>
  );
}
