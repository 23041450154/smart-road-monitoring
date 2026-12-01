"use client";

import Link from "next/link";
import { ArrowRight, CheckCircle2, MessageSquare, Send, User as UserIcon, X } from "lucide-react";
import { type FormEvent, useEffect, useState } from "react";
import { mutateApi } from "@/lib/api";
import { useAuth } from "@/lib/auth-context";
import type { CommentItem } from "@/lib/types";
import { cleanCameraName } from "@/lib/utils";

interface CameraOption {
  id: number;
  name: string;
  road_name: string;
}

interface CommentModalProps {
  open: boolean;
  onClose: () => void;
  cameras?: CameraOption[];
  onSubmitted?: (comment: CommentItem) => void;
}

const GUEST_NAME_KEY = "smartroad_guest_name";

export function CommentModal({ open, onClose, cameras, onSubmitted }: CommentModalProps) {
  const { user } = useAuth();
  const [guestName, setGuestName] = useState("");
  const [selectedCameraId, setSelectedCameraId] = useState<string>("");
  const [content, setContent] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [sentSuccess, setSentSuccess] = useState(false);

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

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        onClose();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, onClose]);

  if (!open) return null;

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setErrorMsg(null);
    setSentSuccess(false);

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

    const targetCameraId = selectedCameraId ? Number(selectedCameraId) : null;

    setSubmitting(true);
    try {
      const created = await mutateApi<CommentItem>("/api/comments", "POST", {
        camera_id: targetCameraId,
        author_name: user ? undefined : trimmedGuest,
        content: trimmedContent,
      });
      if (!user && typeof window !== "undefined") {
        try {
          localStorage.setItem(GUEST_NAME_KEY, trimmedGuest);
        } catch {
          // ignore
        }
      }
      setContent("");
      setSentSuccess(true);
      onSubmitted?.(created);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Gagal mengirim komentar.");
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div
      className="fixed inset-0 z-[1200] flex items-center justify-center bg-slate-950/50 p-4 backdrop-blur-[2px]"
      onClick={onClose}
      role="dialog"
      aria-modal="true"
      aria-labelledby="comment-modal-title"
    >
      <div
        className="w-full max-w-lg overflow-hidden rounded-xl border border-slate-200 bg-white shadow-xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-start justify-between gap-3 bg-[#003087] px-5 py-4 text-white">
          <div className="flex items-start gap-2.5 min-w-0">
            <span className="mt-0.5 grid size-8 shrink-0 place-items-center rounded-lg bg-white/15 text-white">
              <MessageSquare size={15} aria-hidden="true" />
            </span>
            <div className="min-w-0">
              <h2 id="comment-modal-title" className="text-sm sm:text-base font-bold leading-snug">
                Terima Kasih Sudah Pakai LAJU Palembang
              </h2>
              <p className="mt-0.5 text-xs text-blue-100 leading-relaxed">
                Kalau ada saran fitur, info lalu lintas, atau hal yang perlu dibenahi, yuk bagikan komentar kamu di sini.
              </p>
            </div>
          </div>

          <button
            type="button"
            onClick={onClose}
            aria-label="Tutup pop-up masukan"
            className="rounded-lg p-1.5 text-blue-100 hover:bg-white/15 hover:text-white transition cursor-pointer shrink-0"
          >
            <X size={16} aria-hidden="true" />
          </button>
        </div>

        <form onSubmit={handleSubmit} className="p-5 space-y-3.5">
          {sentSuccess && (
            <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2 rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 text-xs text-emerald-900">
              <div className="flex items-center gap-1.5 font-medium">
                <CheckCircle2 size={14} className="text-emerald-600 shrink-0" aria-hidden="true" />
                <span>Terima kasih! Komentar kamu berhasil dikirim.</span>
              </div>
              <Link
                href="/comments"
                onClick={onClose}
                className="inline-flex items-center gap-1 font-semibold text-emerald-800 hover:underline shrink-0"
              >
                <span>Lihat semua komentar</span>
                <ArrowRight size={12} aria-hidden="true" />
              </Link>
            </div>
          )}

          {user ? (
            <div className="inline-flex items-center gap-1.5 rounded-md border border-emerald-200 bg-emerald-50 px-2.5 py-1.5 text-xs text-emerald-900">
              <UserIcon size={13} aria-hidden="true" />
              <span>
                Berkomentar sebagai <b>{user.name}</b>
              </span>
            </div>
          ) : (
            <div>
              <label htmlFor="modal-guest-name" className="block text-xs font-medium text-slate-700 mb-1">
                Nama Anda
              </label>
              <input
                id="modal-guest-name"
                type="text"
                value={guestName}
                onChange={(e) => setGuestName(e.target.value)}
                placeholder="Nama Anda"
                maxLength={80}
                required
                className="w-full rounded-lg border border-zinc-300 bg-white px-3 py-2 text-xs sm:text-sm text-slate-900 placeholder:text-slate-400 focus:border-[#003087] focus:outline-none"
              />
            </div>
          )}

          {cameras && cameras.length > 0 && (
            <div>
              <label htmlFor="modal-camera-select" className="block text-xs font-medium text-slate-700 mb-1">
                Lokasi / Titik CCTV (opsional)
              </label>
              <select
                id="modal-camera-select"
                value={selectedCameraId}
                onChange={(e) => setSelectedCameraId(e.target.value)}
                className="w-full rounded-lg border border-zinc-300 bg-white px-3 py-2 text-xs sm:text-sm text-slate-800 focus:border-[#003087] focus:outline-none"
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

          <div>
            <label htmlFor="modal-comment-body" className="block text-xs font-medium text-slate-700 mb-1">
              Komentar / Masukan
            </label>
            <textarea
              id="modal-comment-body"
              value={content}
              onChange={(e) => setContent(e.target.value)}
              placeholder="Tulis saran fitur, info kondisi jalan, atau masukan kamu di sini..."
              rows={4}
              maxLength={600}
              required
              className="w-full rounded-lg border border-zinc-300 bg-white px-3 py-2 text-xs sm:text-sm text-slate-900 placeholder:text-slate-400 focus:border-[#003087] focus:outline-none resize-y"
            />
            <div className="mt-1 flex items-center justify-between text-[11px] text-slate-500">
              <span>{content.length}/600</span>
            </div>
          </div>

          {errorMsg && (
            <p className="text-xs font-medium text-rose-700" role="alert">
              {errorMsg}
            </p>
          )}

          <div className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-100 pt-3">
            <Link
              href="/comments"
              onClick={onClose}
              className="inline-flex items-center gap-1 text-xs font-semibold text-[#003087] hover:underline"
            >
              <span>Lihat semua komentar</span>
              <ArrowRight size={12} aria-hidden="true" />
            </Link>

            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={onClose}
                className="rounded-lg border border-zinc-200 bg-white px-3.5 py-2 text-xs font-medium text-slate-700 hover:bg-zinc-50 transition cursor-pointer"
              >
                Tutup
              </button>
              <button
                type="submit"
                disabled={submitting}
                className="inline-flex items-center gap-1.5 rounded-lg bg-[#003087] px-4 py-2 text-xs font-semibold text-white shadow-2xs hover:bg-[#00246b] transition cursor-pointer disabled:opacity-50"
              >
                <Send size={12} aria-hidden="true" />
                <span>{submitting ? "Mengirim..." : "Kirim Komentar"}</span>
              </button>
            </div>
          </div>
        </form>
      </div>
    </div>
  );
}
