"use client";

import L from "leaflet";
import { useEffect, useMemo, useState } from "react";
import {
  Bike,
  Bus,
  Car,
  ChevronDown,
  ChevronUp,
  Crosshair,
  ExternalLink,
  Layers,
  MapPin,
  Maximize2,
  Minus,
  Plus,
  Radio,
  Search,
  Truck,
  Video,
  X,
} from "lucide-react";
import Link from "next/link";
import { MapContainer, Marker, TileLayer, Tooltip, useMap } from "react-leaflet";
import { StatusBadge } from "@/components/ui";
import { getStreamUrl } from "@/lib/api";
import { PALEMBANG_CENTER } from "@/lib/map-utils";
import type { Camera, TrafficCurrent, TrafficStatus } from "@/lib/types";
import { cleanCameraName, cn, fiveMinuteWindowLabel } from "@/lib/utils";

type BasemapId = "osm" | "satellite";
type FilterStatus = "ALL" | TrafficStatus;

const BASEMAPS: Record<
  BasemapId,
  { label: string; url: string; attribution: string; maxZoom: number }
> = {
  osm: {
    label: "OpenStreet",
    url: "https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png",
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>',
    maxZoom: 19,
  },
  satellite: {
    label: "Satelit",
    url: "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
    attribution: "Tiles &copy; Esri",
    maxZoom: 18,
  },
};

function getStatusAccent(status?: TrafficStatus): {
  pinBg: string;
  dot: string;
  label: string;
} {
  switch (status) {
    case "LANCAR":
      return { pinBg: "#0057B8", dot: "bg-emerald-500", label: "Lancar" };
    case "SEDANG":
      return { pinBg: "#D97706", dot: "bg-amber-500", label: "Sedang" };
    case "PADAT":
      return { pinBg: "#EA580C", dot: "bg-orange-500", label: "Padat" };
    case "MACET":
      return { pinBg: "#DC2626", dot: "bg-rose-600", label: "Macet" };
    default:
      return { pinBg: "#0057B8", dot: "bg-emerald-500", label: "Aktif" };
  }
}

function createCctvPinIcon(status: TrafficStatus | undefined, selected: boolean) {
  const { pinBg } = getStatusAccent(status);
  const size = selected ? 40 : 34;
  const ring = selected
    ? "box-shadow: 0 0 0 4px rgba(0, 87, 184, 0.32), 0 6px 14px rgba(0, 32, 96, 0.38);"
    : "box-shadow: 0 3px 8px rgba(0, 32, 96, 0.30);";

  return L.divIcon({
    className: "palembang-cctv-pin",
    html: `
      <div style="
        width: ${size}px;
        height: ${size}px;
        background: ${pinBg};
        border: 2.5px solid #ffffff;
        border-radius: 50% 50% 50% 0;
        transform: rotate(-45deg);
        display: flex;
        align-items: center;
        justify-content: center;
        transition: transform 0.15s ease, box-shadow 0.15s ease;
        ${ring}
      ">
        <svg
          xmlns="http://www.w3.org/2000/svg"
          width="${selected ? 18 : 15}"
          height="${selected ? 18 : 15}"
          viewBox="0 0 24 24"
          fill="none"
          stroke="#ffffff"
          stroke-width="2.2"
          stroke-linecap="round"
          stroke-linejoin="round"
          style="transform: rotate(45deg);"
        >
          <path d="m16 13 5.223 3.482a.5.5 0 0 0 .777-.416V7.87a.5.5 0 0 0-.752-.432L16 10.5"/>
          <rect x="2" y="6" width="14" height="12" rx="2"/>
        </svg>
      </div>
    `,
    iconSize: [size, size],
    iconAnchor: [size / 2, size],
    tooltipAnchor: [0, -size + 4],
  });
}

function MapFlyController({
  target,
  resetTick,
}: {
  target: { lat: number; lng: number; tick: number } | null;
  resetTick: number;
}) {
  const map = useMap();

  useEffect(() => {
    if (!target) return;
    map.flyTo([target.lat, target.lng], Math.max(map.getZoom(), 15), {
      duration: 0.65,
    });
  }, [map, target]);

  useEffect(() => {
    if (resetTick === 0) return;
    map.flyTo(PALEMBANG_CENTER, 13, { duration: 0.6 });
  }, [map, resetTick]);

  return null;
}

function ZoomControls({ onReset }: { onReset: () => void }) {
  const map = useMap();
  return (
    <div className="absolute bottom-14 right-3 sm:bottom-16 z-[450] flex flex-col overflow-hidden rounded-lg border border-slate-200 bg-white shadow-md">
      <button
        type="button"
        onClick={() => map.zoomIn()}
        aria-label="Perbesar peta"
        title="Perbesar peta"
        className="flex size-9 items-center justify-center border-b border-slate-200 text-slate-700 hover:bg-slate-100 hover:text-slate-950 transition-colors"
      >
        <Plus size={16} aria-hidden="true" />
      </button>
      <button
        type="button"
        onClick={() => map.zoomOut()}
        aria-label="Perkecil peta"
        title="Perkecil peta"
        className="flex size-9 items-center justify-center border-b border-slate-200 text-slate-700 hover:bg-slate-100 hover:text-slate-950 transition-colors"
      >
        <Minus size={16} aria-hidden="true" />
      </button>
      <button
        type="button"
        onClick={onReset}
        aria-label="Pusatkan ke Kota Palembang"
        title="Pusatkan ke Kota Palembang"
        className="flex size-9 items-center justify-center text-slate-700 hover:bg-slate-100 hover:text-[#003087] transition-colors"
      >
        <Crosshair size={15} aria-hidden="true" />
      </button>
    </div>
  );
}

export interface PalembangCctvMapProps {
  cameras: Camera[];
  traffic: TrafficCurrent[];
  searchQuery: string;
  onSearchChange: (value: string) => void;
  statusFilter: FilterStatus;
  onStatusFilterChange: (status: FilterStatus) => void;
  statusCounts: Record<FilterStatus, number>;
}

export default function PalembangCctvMap({
  cameras,
  traffic,
  searchQuery,
  onSearchChange,
  statusFilter,
  onStatusFilterChange,
  statusCounts,
}: PalembangCctvMapProps) {
  const [basemap, setBasemap] = useState<BasemapId>("osm");
  const [selectedCameraId, setSelectedCameraId] = useState<number | null>(null);
  const [flyTarget, setFlyTarget] = useState<{ lat: number; lng: number; tick: number } | null>(null);
  const [resetTick, setResetTick] = useState(0);
  const [mobileListOpen, setMobileListOpen] = useState(false);
  const [streamKey, setStreamKey] = useState(0);
  const [streamError, setStreamError] = useState(false);

  const trafficByCam = useMemo(() => {
    const map = new Map<number, TrafficCurrent>();
    for (const item of traffic) {
      map.set(item.camera_id, item);
    }
    return map;
  }, [traffic]);

  const selectedCamera = useMemo(
    () => cameras.find((c) => c.id === selectedCameraId) ?? null,
    [cameras, selectedCameraId],
  );
  const selectedTraffic = selectedCamera ? trafficByCam.get(selectedCamera.id) : undefined;

  function handleSelectCamera(cam: Camera) {
    setSelectedCameraId(cam.id);
    setStreamError(false);
    setStreamKey((k) => k + 1);
    setFlyTarget((prev) => ({ lat: cam.latitude, lng: cam.longitude, tick: (prev?.tick ?? 0) + 1 }));
    setMobileListOpen(false);
  }

  const activeTile = BASEMAPS[basemap];

  return (
    <div className="relative h-[calc(100vh-11.5rem)] min-h-[540px] w-full overflow-hidden rounded-xl border border-slate-200 bg-slate-200 shadow-xs">
      <MapContainer
        center={PALEMBANG_CENTER}
        zoom={13}
        zoomControl={false}
        scrollWheelZoom
        className="z-0 h-full w-full"
      >
        <TileLayer
          key={basemap}
          attribution={activeTile.attribution}
          url={activeTile.url}
          maxZoom={activeTile.maxZoom}
        />

        <MapFlyController target={flyTarget} resetTick={resetTick} />
        <ZoomControls onReset={() => setResetTick((t) => t + 1)} />

        {cameras.map((camera) => {
          const item = trafficByCam.get(camera.id);
          const isSelected = camera.id === selectedCameraId;
          const icon = createCctvPinIcon(item?.traffic_status, isSelected);
          const displayName = cleanCameraName(camera.name);

          return (
            <Marker
              key={`palembang-cam-${camera.id}`}
              position={[camera.latitude, camera.longitude]}
              icon={icon}
              zIndexOffset={isSelected ? 500 : 100}
              eventHandlers={{
                click: () => handleSelectCamera(camera),
              }}
            >
              <Tooltip direction="top" offset={[0, -4]} opacity={0.96}>
                <div className="text-xs">
                  <div className="font-semibold text-slate-900">{displayName}</div>
                  <div className="text-[11px] text-slate-600">
                    {item ? `${item.traffic_status} · ${item.rolling_5_minute} kend / 5m` : camera.road_name}
                  </div>
                </div>
              </Tooltip>
            </Marker>
          );
        })}
      </MapContainer>

      {/* Mobile Floating List Toggle Button */}
      <button
        type="button"
        onClick={() => setMobileListOpen((v) => !v)}
        className="absolute top-3 left-3 z-[460] flex md:hidden items-center gap-2 rounded-lg bg-[#003087] px-3.5 py-2.5 text-xs font-semibold text-white shadow-md"
      >
        <Video size={14} aria-hidden="true" />
        <span>Daftar CCTV ({cameras.length})</span>
        {mobileListOpen ? <ChevronUp size={14} aria-hidden="true" /> : <ChevronDown size={14} aria-hidden="true" />}
      </button>

      {/* Left Floating Overlay Panel (Authentic CCTV Kota Palembang Card) */}
      <aside
        aria-label="Daftar Kamera CCTV pada Peta"
        className={cn(
          "absolute left-3 z-[455] flex w-[calc(100%-24px)] sm:w-[320px] flex-col overflow-hidden rounded-xl border border-slate-200/90 bg-white shadow-lg transition-all",
          "top-14 bottom-3 md:top-3 md:bottom-3 max-h-[calc(100%-24px)]",
          mobileListOpen ? "flex" : "hidden md:flex",
        )}
      >
        {/* Palembang Civic Navy Header */}
        <div className="bg-[#003087] px-4 py-3 text-white shrink-0">
          <div className="flex items-center gap-2">
            <Radio size={15} className="text-sky-300 shrink-0" aria-hidden="true" />
            <h2 className="text-sm font-bold tracking-tight">Peta Kamera CCTV</h2>
          </div>
          <p className="mt-0.5 text-[11px] text-blue-100">
            Klik pada kamera untuk melihat tayangan langsung
          </p>
        </div>

        {/* Subheader + Online Count */}
        <div className="flex items-center justify-between border-b border-slate-100 px-3.5 py-2.5 shrink-0">
          <div className="flex items-center gap-2">
            <span className="flex size-7 items-center justify-center rounded-full bg-[#003087] text-white">
              <Video size={13} aria-hidden="true" />
            </span>
            <span className="text-xs font-bold text-slate-900">Daftar CCTV</span>
          </div>
          <span className="inline-flex items-center gap-1.5 rounded-full bg-emerald-50 border border-emerald-200 px-2.5 py-0.5 text-[11px] font-semibold text-emerald-700 tabular">
            <span className="size-1.5 rounded-full bg-emerald-500" aria-hidden="true" />
            {cameras.length} Online
          </span>
        </div>

        {/* Search + Status Pills */}
        <div className="space-y-2 border-b border-slate-100 px-3.5 py-2.5 shrink-0 bg-slate-50/70">
          <div className="relative">
            <Search
              size={13}
              aria-hidden="true"
              className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-slate-500"
            />
            <input
              type="text"
              value={searchQuery}
              onChange={(e) => onSearchChange(e.target.value)}
              placeholder="Cari nama kamera..."
              aria-label="Cari nama kamera"
              className="h-9 w-full rounded-lg border border-slate-200 bg-white pl-8 pr-8 text-xs text-slate-900 placeholder:text-slate-500 focus:border-[#0057B8] focus:outline-none"
            />
            {searchQuery && (
              <button
                type="button"
                onClick={() => onSearchChange("")}
                aria-label="Hapus pencarian"
                className="absolute right-2 top-1/2 -translate-y-1/2 rounded p-1 text-slate-500 hover:text-slate-900"
              >
                <X size={12} aria-hidden="true" />
              </button>
            )}
          </div>

          <div className="flex items-center gap-1 overflow-x-auto pb-0.5">
            {(
              [
                { key: "ALL", label: `Semua (${statusCounts.ALL})` },
                { key: "LANCAR", label: `Lancar (${statusCounts.LANCAR})` },
                ...(statusCounts.SEDANG > 0 ? [{ key: "SEDANG" as const, label: `Sedang (${statusCounts.SEDANG})` }] : []),
                { key: "PADAT", label: `Padat (${statusCounts.PADAT})` },
                { key: "MACET", label: `Macet (${statusCounts.MACET})` },
              ] as const
            ).map((tab) => (
              <button
                key={tab.key}
                type="button"
                onClick={() => onStatusFilterChange(tab.key)}
                className={cn(
                  "shrink-0 rounded-md px-2 py-1 text-[10px] font-semibold transition-colors",
                  statusFilter === tab.key
                    ? "bg-[#003087] text-white"
                    : "bg-white border border-slate-200 text-slate-700 hover:bg-slate-100",
                )}
              >
                {tab.label}
              </button>
            ))}
          </div>
        </div>

        {/* Scrollable Camera List */}
        <div className="flex-1 overflow-y-auto divide-y divide-slate-100 p-2 space-y-1">
          {cameras.length === 0 ? (
            <div className="py-10 text-center">
              <p className="text-xs font-semibold text-slate-800">Kamera tidak ditemukan</p>
              <button
                type="button"
                onClick={() => {
                  onSearchChange("");
                  onStatusFilterChange("ALL");
                }}
                className="mt-2 rounded-md border border-slate-200 bg-white px-2.5 py-1 text-[11px] font-medium text-slate-700 hover:bg-slate-50"
              >
                Reset Filter
              </button>
            </div>
          ) : (
            cameras.map((camera) => {
              const item = trafficByCam.get(camera.id);
              const active = camera.id === selectedCameraId;
              const accent = getStatusAccent(item?.traffic_status);
              const displayName = cleanCameraName(camera.name);

              return (
                <button
                  key={camera.id}
                  type="button"
                  onClick={() => handleSelectCamera(camera)}
                  className={cn(
                    "w-full flex items-center justify-between gap-2.5 rounded-lg border px-2.5 py-2.5 text-left transition-colors",
                    active
                      ? "border-[#0057B8] bg-blue-50/90"
                      : "border-transparent bg-white hover:border-slate-200 hover:bg-slate-50",
                  )}
                >
                  <div className="flex items-center gap-2.5 min-w-0">
                    <span
                      className={cn(
                        "flex size-8 shrink-0 items-center justify-center rounded-lg border",
                        active
                          ? "border-[#0057B8] bg-[#003087] text-white"
                          : "border-slate-200 bg-slate-100 text-slate-700",
                      )}
                    >
                      <Video size={14} aria-hidden="true" />
                    </span>
                    <div className="min-w-0">
                      <p className="truncate text-xs font-bold text-slate-900">
                        CCTV {displayName}
                      </p>
                      <p className="truncate text-[11px] text-slate-600">
                        {camera.road_name}
                      </p>
                      <div className="mt-1 flex items-center gap-2 text-[10px] text-slate-600">
                        <span className="inline-flex items-center gap-1 font-semibold text-slate-700">
                          <span className={cn("size-1.5 rounded-full", accent.dot)} aria-hidden="true" />
                          {item?.traffic_status ?? "LIVE"}
                        </span>
                        <span aria-hidden="true">·</span>
                        <span className="font-mono tabular">
                          {item?.rolling_5_minute ?? 0} kend/5m
                        </span>
                      </div>
                    </div>
                  </div>
                  <MapPin
                    size={15}
                    aria-hidden="true"
                    className={cn("shrink-0", active ? "text-[#003087]" : "text-slate-400")}
                  />
                </button>
              );
            })
          )}
        </div>
      </aside>

      {/* Live CCTV Preview Drawer/Card on Top-Right when a Camera is Selected */}
      {selectedCamera && (
        <section
          aria-label={`Tayangan langsung ${cleanCameraName(selectedCamera.name)}`}
          className="absolute top-3 right-3 z-[465] w-[calc(100%-24px)] sm:w-[400px] overflow-hidden rounded-xl border border-slate-200 bg-white shadow-xl"
        >
          <div className="flex items-center justify-between gap-2 bg-[#003087] px-3.5 py-2.5 text-white">
            <div className="min-w-0">
              <div className="flex items-center gap-1.5">
                <span className="size-2 rounded-full bg-emerald-400 animate-pulse shrink-0" aria-hidden="true" />
                <h3 className="truncate text-xs font-bold">
                  {cleanCameraName(selectedCamera.name)}
                </h3>
              </div>
              <p className="truncate text-[11px] text-blue-100">
                {selectedCamera.road_name}
              </p>
            </div>
            <button
              type="button"
              onClick={() => setSelectedCameraId(null)}
              aria-label="Tutup pratinjau CCTV"
              className="rounded-md p-1.5 text-blue-100 hover:bg-white/15 hover:text-white transition-colors shrink-0"
            >
              <X size={15} aria-hidden="true" />
            </button>
          </div>

          <div className="relative aspect-video w-full bg-slate-950">
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img
              key={`${selectedCamera.id}-${streamKey}`}
              src={`${getStreamUrl()}/api/cameras/${selectedCamera.id}/stream/video?v=${streamKey}`}
              alt={`Live stream ${cleanCameraName(selectedCamera.name)}`}
              width={640}
              height={360}
              className="h-full w-full object-cover"
              onLoad={() => setStreamError(false)}
              onError={() => {
                setStreamError(true);
                setTimeout(() => setStreamKey((k) => k + 1), 1500);
              }}
            />
            {streamError && (
              <div className="absolute inset-0 flex items-center justify-center bg-slate-950/75 text-xs text-slate-200">
                Menyambung ulang siaran CCTV...
              </div>
            )}
          </div>

          <div className="p-3.5 space-y-3">
            <div className="flex items-center justify-between gap-2">
              <div>
                <p className="text-[11px] font-medium text-slate-600">
                  Akumulasi 5 Menit ({fiveMinuteWindowLabel(selectedTraffic?.timestamp)})
                </p>
                <p className="text-lg font-bold text-slate-900 tabular">
                  {selectedTraffic?.rolling_5_minute ?? 0}{" "}
                  <span className="text-xs font-normal text-slate-600">
                    kendaraan ({selectedTraffic?.vehicles_per_minute ?? 0}/mnt)
                  </span>
                </p>
                {selectedTraffic?.avg_speed_kmh != null && (
                  <p className="text-[11px] font-medium text-[#003087] tabular">
                    Estimasi laju: {Math.round(selectedTraffic.avg_speed_kmh)} km/jam
                  </p>
                )}
              </div>
              <StatusBadge status={selectedTraffic?.traffic_status ?? "LANCAR"} />
            </div>

            <div className="grid grid-cols-4 gap-1.5 text-center">
              {[
                { label: "Motor", val: selectedTraffic?.motorcycle_count ?? 0, Icon: Bike },
                { label: "Mobil", val: selectedTraffic?.car_count ?? 0, Icon: Car },
                { label: "Bus", val: selectedTraffic?.bus_count ?? 0, Icon: Bus },
                { label: "Truk", val: selectedTraffic?.truck_count ?? 0, Icon: Truck },
              ].map(({ label, val, Icon }) => (
                <div
                  key={label}
                  className="rounded-lg border border-slate-200 bg-slate-50 px-1.5 py-1.5"
                >
                  <div className="flex items-center justify-center gap-1 text-[10px] text-slate-600">
                    <Icon size={11} aria-hidden="true" />
                    <span>{label}</span>
                  </div>
                  <div className="mt-0.5 text-xs font-bold text-slate-900 tabular">
                    {val}
                  </div>
                </div>
              ))}
            </div>

            <div className="flex items-center gap-2 pt-1">
              <Link
                href={`/cctv/${selectedCamera.id}`}
                className="flex-1 inline-flex items-center justify-center gap-1.5 rounded-lg bg-[#003087] px-3 py-2 text-xs font-semibold text-white hover:bg-[#002366] transition-colors"
              >
                <Maximize2 size={13} aria-hidden="true" />
                <span>Buka Layar Penuh & Grafik</span>
                <ExternalLink size={12} aria-hidden="true" />
              </Link>
            </div>
          </div>
        </section>
      )}

      {/* Bottom-Right Basemap Switcher (Matches CCTV Kota Palembang Bottom-Right Pill) */}
      <div
        role="group"
        aria-label="Pilih gaya peta"
        className="absolute bottom-3 right-3 z-[450] inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white p-1 shadow-md"
      >
        <Layers size={13} className="ml-1.5 mr-0.5 text-slate-500 hidden sm:block" aria-hidden="true" />
        {(["osm", "satellite"] as const).map((id) => (
          <button
            key={id}
            type="button"
            aria-pressed={basemap === id}
            onClick={() => setBasemap(id)}
            className={cn(
              "rounded-md px-2.5 py-1 text-[11px] font-semibold transition-colors",
              basemap === id
                ? "bg-[#003087] text-white"
                : "text-slate-700 hover:bg-slate-100 hover:text-slate-900",
            )}
          >
            {BASEMAPS[id].label}
          </button>
        ))}
      </div>
    </div>
  );
}
