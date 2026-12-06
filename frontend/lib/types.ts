export type TrafficStatus = "LANCAR" | "SEDANG" | "PADAT" | "MACET";
export type Trend = "MENURUN" | "STABIL" | "MENINGKAT";

export interface Camera {
  id: number;
  name: string;
  road_name: string;
  latitude: number;
  longitude: number;
  stream_type: string;
  is_active: boolean;
  is_demo: boolean;
  low_threshold: number;
  medium_threshold: number;
  high_threshold: number;
  counting_line: number[][] | null;
  created_at: string;
}

export interface TrafficCurrent {
  camera_id: number;
  camera_name: string;
  road_name: string;
  timestamp: string | null;
  motorcycle_count: number;
  car_count: number;
  bus_count: number;
  truck_count: number;
  total_count: number;
  vehicles_per_minute: number;
  rolling_5_minute: number;
  rolling_15_minute: number;
  avg_speed_kmh?: number | null;
  congestion_score: number;
  traffic_status: TrafficStatus;
  trend: Trend;
  is_demo: boolean;
}

export interface Summary {
  cctv_online: number;
  vehicles_last_5_minutes: number;
  congested_roads: number;
  detected_potholes: number;
  avg_speed_kmh?: number | null;
  total_users?: number;
  total_routes?: number;
  active_users?: number;
  generated_at: string;
  demo_mode: boolean;
}

export interface Snapshot {
  id: number;
  camera_id: number;
  timestamp: string;
  motorcycle_count: number;
  car_count: number;
  bus_count: number;
  truck_count: number;
  total_count: number;
  avg_speed_kmh?: number | null;
  congestion_score: number;
  traffic_status: TrafficStatus;
}

export interface HourlyProfileItem {
  hour: number;
  hour_label: string;
  avg_total_count: number;
  avg_vehicles_per_minute: number;
  avg_congestion_score: number;
  traffic_status: TrafficStatus;
  sample_count: number;
  is_peak_hour: boolean;
}

export interface HourlyProfileResponse {
  camera_id: number;
  camera_name: string;
  road_name: string;
  profile: HourlyProfileItem[];
  morning_peak: string | null;
  evening_peak: string | null;
  total_samples: number;
}

export interface TrafficPredictionResponse {
  camera_id: number;
  camera_name: string;
  road_name: string;
  queried_hour: number;
  queried_time_label: string;
  predicted_status: TrafficStatus;
  congestion_score: number;
  avg_vehicles_per_minute: number;
  confidence_level: string;
  is_peak_hour: boolean;
  sample_count: number;
  recommendation: string;
}

export interface AreaHourlyInsight {
  camera_id: number;
  camera_name: string;
  road_name: string;
  morning_peak: string | null;
  evening_peak: string | null;
  peak_score: number;
  hourly_status: TrafficStatus[];
  hourly_scores: number[];
  hourly_vpm: number[];
}

export interface PeakAreaHighlight {
  camera_id: number;
  camera_name: string;
  road_name: string;
  peak_window: string;
  traffic_status: TrafficStatus;
  congestion_score: number;
  avg_vehicles_per_minute: number;
}

export interface CityHourlyInsightsResponse {
  current_hour: number;
  current_time_label: string;
  areas: AreaHourlyInsight[];
  city_morning_peak: string;
  city_evening_peak: string;
  morning_peak_areas: PeakAreaHighlight[];
  evening_peak_areas: PeakAreaHighlight[];
  quietest_hours: string[];
}

export interface Pothole {
  id: number;
  latitude: number;
  longitude: number;
  road_name: string | null;
  confidence: number;
  severity: "unknown" | "low" | "medium" | "high";
  image_path: string | null;
  detected_at: string;
  status: "active" | "repaired" | "unverified";
}


export interface Route {
  id: number;
  user_id: number;
  name: string;
  route_type: "commute_to_work" | "commute_home" | "custom";
  start_latitude: number;
  start_longitude: number;
  destination_latitude: number;
  destination_longitude: number;
  path: [number, number][];
  notification_time: string | null;
  is_active: boolean;
  created_at: string;
}

export interface RouteTraffic {
  route: Route;
  cameras: TrafficCurrent[];
}

export interface Briefing {
  route_id: number;
  route_name: string;
  route_type: Route["route_type"];
  overall_status: TrafficStatus;
  traffic: TrafficCurrent[];
  potholes: Pothole[];
  issues: Array<{ type: string; road: string | null; status?: string; trend?: string; severity?: string }>;
  message: string;
  generated_at: string;
}

export type UserRole = "admin" | "user";

export interface User {
  id: number;
  name: string;
  email: string | null;
  role: UserRole;
  phone_number: string | null;
  wa_notifications_enabled: boolean;
  notification_lead_minutes: number;
  is_verified?: boolean;
  timezone: string;
  created_at: string;
  routes_count?: number;
}

export interface SendOtpResponse {
  message: string;
  email: string;
  expires_in_minutes: number;
  dev_otp?: string | null;
}

export interface AuthResponse {
  access_token: string;
  token_type: string;
  user: User;
}

export interface UpcomingBriefingItem {
  user_id: number;
  user_name: string;
  phone_number: string | null;
  route_id: number;
  route_name: string;
  scheduled_time: string;
  notification_lead_minutes: number;
  minutes_until_departure: number;
  overall_status: TrafficStatus;
  message: string;
  send_ready: boolean;
}

export interface WhatsAppTestResponse {
  route_id: number;
  route_name: string;
  recipient_name: string;
  recipient_phone: string | null;
  overall_status: TrafficStatus;
  message: string;
  delivery_channel: string;
  simulated_status: string;
}

export interface AdminStats {
  total_users: number;
  users_with_whatsapp: number;
  total_routes: number;
  active_cameras: number;
  verified_users?: number;
}

export type CommentConditionTag = "LANCAR" | "PADAT" | "MACET" | "INSIDEN" | "BANJIR";

export interface CommentItem {
  id: number;
  camera_id: number | null;
  camera_name: string | null;
  road_name: string | null;
  user_id: number | null;
  author_name: string;
  author_role: string;
  is_verified_user: boolean;
  content: string;
  condition_tag: CommentConditionTag | null;
  created_at: string;
}
