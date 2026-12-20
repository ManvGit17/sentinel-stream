"""Columns of the corrected CIC-IDS2017 CSVs (Engelen et al.), as read from the real header.

Inspected 2026-12-19: five files (monday.csv ... friday.csv) with 91 columns. Timestamps are
UTC: Tuesday's FTP-Patator flows (172.16.0.1 -> 192.168.10.50:21) start at 2017-07-04 12:17:52.

WARNING for model training: `attempted_category` comes from the labelling, not from the traffic
(-1 unless the flow is an attack attempt). It leaks ground truth and must not be a model input.
"""

from __future__ import annotations

from datetime import UTC

SRC_IP = "Src IP"
SRC_PORT = "Src Port"
DST_IP = "Dst IP"
DST_PORT = "Dst Port"
PROTOCOL = "Protocol"
TIMESTAMP = "Timestamp"
LABEL = "Label"

TIMESTAMP_FORMAT = "%Y-%m-%d %H:%M:%S%.f"  # polars / chrono syntax
TIMEZONE = UTC

ATTEMPTED_SUFFIX = " - Attempted"

# Real header name -> feature name. `id` and `Flow ID` are identifiers and are left out.
COLUMN_MAP: dict[str, str] = {
    "Flow Duration": "flow_duration",
    "Total Fwd Packet": "total_fwd_packet",
    "Total Bwd packets": "total_bwd_packets",
    "Total Length of Fwd Packet": "total_length_of_fwd_packet",
    "Total Length of Bwd Packet": "total_length_of_bwd_packet",
    "Fwd Packet Length Max": "fwd_packet_length_max",
    "Fwd Packet Length Min": "fwd_packet_length_min",
    "Fwd Packet Length Mean": "fwd_packet_length_mean",
    "Fwd Packet Length Std": "fwd_packet_length_std",
    "Bwd Packet Length Max": "bwd_packet_length_max",
    "Bwd Packet Length Min": "bwd_packet_length_min",
    "Bwd Packet Length Mean": "bwd_packet_length_mean",
    "Bwd Packet Length Std": "bwd_packet_length_std",
    "Flow Bytes/s": "flow_bytes_s",
    "Flow Packets/s": "flow_packets_s",
    "Flow IAT Mean": "flow_iat_mean",
    "Flow IAT Std": "flow_iat_std",
    "Flow IAT Max": "flow_iat_max",
    "Flow IAT Min": "flow_iat_min",
    "Fwd IAT Total": "fwd_iat_total",
    "Fwd IAT Mean": "fwd_iat_mean",
    "Fwd IAT Std": "fwd_iat_std",
    "Fwd IAT Max": "fwd_iat_max",
    "Fwd IAT Min": "fwd_iat_min",
    "Bwd IAT Total": "bwd_iat_total",
    "Bwd IAT Mean": "bwd_iat_mean",
    "Bwd IAT Std": "bwd_iat_std",
    "Bwd IAT Max": "bwd_iat_max",
    "Bwd IAT Min": "bwd_iat_min",
    "Fwd PSH Flags": "fwd_psh_flags",
    "Bwd PSH Flags": "bwd_psh_flags",
    "Fwd URG Flags": "fwd_urg_flags",
    "Bwd URG Flags": "bwd_urg_flags",
    "Fwd RST Flags": "fwd_rst_flags",
    "Bwd RST Flags": "bwd_rst_flags",
    "Fwd Header Length": "fwd_header_length",
    "Bwd Header Length": "bwd_header_length",
    "Fwd Packets/s": "fwd_packets_s",
    "Bwd Packets/s": "bwd_packets_s",
    "Packet Length Min": "packet_length_min",
    "Packet Length Max": "packet_length_max",
    "Packet Length Mean": "packet_length_mean",
    "Packet Length Std": "packet_length_std",
    "Packet Length Variance": "packet_length_variance",
    "FIN Flag Count": "fin_flag_count",
    "SYN Flag Count": "syn_flag_count",
    "RST Flag Count": "rst_flag_count",
    "PSH Flag Count": "psh_flag_count",
    "ACK Flag Count": "ack_flag_count",
    "URG Flag Count": "urg_flag_count",
    "CWR Flag Count": "cwr_flag_count",
    "ECE Flag Count": "ece_flag_count",
    "Down/Up Ratio": "down_up_ratio",
    "Average Packet Size": "average_packet_size",
    "Fwd Segment Size Avg": "fwd_segment_size_avg",
    "Bwd Segment Size Avg": "bwd_segment_size_avg",
    "Fwd Bytes/Bulk Avg": "fwd_bytes_bulk_avg",
    "Fwd Packet/Bulk Avg": "fwd_packet_bulk_avg",
    "Fwd Bulk Rate Avg": "fwd_bulk_rate_avg",
    "Bwd Bytes/Bulk Avg": "bwd_bytes_bulk_avg",
    "Bwd Packet/Bulk Avg": "bwd_packet_bulk_avg",
    "Bwd Bulk Rate Avg": "bwd_bulk_rate_avg",
    "Subflow Fwd Packets": "subflow_fwd_packets",
    "Subflow Fwd Bytes": "subflow_fwd_bytes",
    "Subflow Bwd Packets": "subflow_bwd_packets",
    "Subflow Bwd Bytes": "subflow_bwd_bytes",
    "FWD Init Win Bytes": "fwd_init_win_bytes",
    "Bwd Init Win Bytes": "bwd_init_win_bytes",
    "Fwd Act Data Pkts": "fwd_act_data_pkts",
    "Fwd Seg Size Min": "fwd_seg_size_min",
    "Active Mean": "active_mean",
    "Active Std": "active_std",
    "Active Max": "active_max",
    "Active Min": "active_min",
    "Idle Mean": "idle_mean",
    "Idle Std": "idle_std",
    "Idle Max": "idle_max",
    "Idle Min": "idle_min",
    "ICMP Code": "icmp_code",
    "ICMP Type": "icmp_type",
    "Total TCP Flow Time": "total_tcp_flow_time",
    "Attempted Category": "attempted_category",
}
