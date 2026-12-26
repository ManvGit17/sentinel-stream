{{/* Labels. Call with (dict "root" $ "name" "flow-scorer"). */}}
{{- define "sentinelstream.labels" -}}
{{ include "sentinelstream.selector" . }}
app.kubernetes.io/part-of: sentinelstream
app.kubernetes.io/managed-by: {{ .root.Release.Service }}
helm.sh/chart: {{ .root.Chart.Name }}-{{ .root.Chart.Version }}
{{- end }}

{{- define "sentinelstream.selector" -}}
app.kubernetes.io/name: {{ .name }}
app.kubernetes.io/instance: {{ .root.Release.Name }}
{{- end }}

{{/* Call with (dict "root" $ "image" "scorers"). */}}
{{- define "sentinelstream.image" -}}
image: "{{ .root.Values.image.prefix }}{{ .image }}:{{ .root.Values.image.tag }}"
imagePullPolicy: {{ .root.Values.image.pullPolicy }}
{{- end }}

{{/* Pods restart when the shared settings change; Prometheus can discover them. */}}
{{- define "sentinelstream.podAnnotations" -}}
checksum/config: {{ include (print .root.Template.BasePath "/configmap.yaml") .root | sha256sum }}
prometheus.io/scrape: "true"
prometheus.io/port: {{ .port | quote }}
prometheus.io/path: /metrics
{{- end }}

{{/*
Pod-level settings. The uid is numeric because the images name their user, which runAsNonRoot
cannot check. Service links are off: a Service called clickhouse would set CLICKHOUSE_PORT to a
tcp:// address and break the settings.
*/}}
{{- define "sentinelstream.podSpec" -}}
enableServiceLinks: false
automountServiceAccountToken: false
securityContext:
  runAsNonRoot: true
  runAsUser: {{ .uid }}
  runAsGroup: {{ .uid }}
  fsGroup: {{ .uid }}
  seccompProfile:
    type: RuntimeDefault
{{- end }}

{{- define "sentinelstream.containerSecurity" -}}
securityContext:
  allowPrivilegeEscalation: false
  readOnlyRootFilesystem: true
  capabilities:
    drop: ["ALL"]
{{- end }}

{{/* Call with (dict "path" "/healthz" "startupSeconds" 180). The port is named http. */}}
{{- define "sentinelstream.probes" -}}
startupProbe:
  httpGet: {path: {{ .path }}, port: http}
  periodSeconds: 3
  timeoutSeconds: 3
  failureThreshold: {{ div .startupSeconds 3 }}
readinessProbe:
  httpGet: {path: {{ .path }}, port: http}
  periodSeconds: 5
  timeoutSeconds: 3
livenessProbe:
  httpGet: {path: {{ .path }}, port: http}
  periodSeconds: 15
  timeoutSeconds: 5
  failureThreshold: 4
{{- end }}

{{/* Environment entries from the Secret. Call with (dict "root" $ "keys" (list "A" "B")). */}}
{{- define "sentinelstream.secretEnv" -}}
{{- range $i, $key := .keys }}
{{- if $i }}
{{ end }}- name: {{ $key }}
  valueFrom:
    secretKeyRef:
      name: {{ $.root.Values.secretName }}
      key: {{ $key }}
      {{- if $.optional }}
      optional: true
      {{- end }}
{{- end }}
{{- end }}

{{/* A scorer: headless Service, metrics Service and StatefulSet (docs/adr/0043). */}}
{{- define "sentinelstream.scorer" -}}
{{- $root := .root -}}
{{- $v := .values -}}
{{- $label := dict "root" $root "name" .name -}}
apiVersion: v1
kind: Service
metadata:
  name: {{ .name }}-headless
  labels:
    {{- include "sentinelstream.labels" $label | nindent 4 }}
spec:
  clusterIP: None
  selector:
    {{- include "sentinelstream.selector" $label | nindent 4 }}
  ports:
    - {name: http, port: {{ $v.port }}, targetPort: http}
---
apiVersion: v1
kind: Service
metadata:
  name: {{ .name }}
  labels:
    {{- include "sentinelstream.labels" $label | nindent 4 }}
spec:
  selector:
    {{- include "sentinelstream.selector" $label | nindent 4 }}
  ports:
    - {name: http, port: {{ $v.port }}, targetPort: http}
---
apiVersion: apps/v1
kind: StatefulSet
metadata:
  name: {{ .name }}
  labels:
    {{- include "sentinelstream.labels" $label | nindent 4 }}
spec:
  serviceName: {{ .name }}-headless
  {{- if not $v.autoscaling.enabled }}
  replicas: {{ $v.replicas }}
  {{- end }}
  # Scorers do not depend on each other, so a scale-up starts all its pods at once.
  podManagementPolicy: Parallel
  selector:
    matchLabels:
      {{- include "sentinelstream.selector" $label | nindent 6 }}
  template:
    metadata:
      labels:
        {{- include "sentinelstream.labels" $label | nindent 8 }}
      annotations:
        {{- include "sentinelstream.podAnnotations" (dict "root" $root "port" $v.port) | nindent 8 }}
    spec:
      {{- include "sentinelstream.podSpec" (dict "uid" 10001) | nindent 6 }}
      terminationGracePeriodSeconds: 30
      containers:
        - name: {{ .name }}
          {{- include "sentinelstream.image" (dict "root" $root "image" "scorers") | nindent 10 }}
          command: [{{ .name | quote }}]
          envFrom:
            - configMapRef: {name: sentinelstream-config}
          env:
            - {name: SERVICE_NAME, value: {{ .name }}}
            - {name: METRICS_PORT, value: {{ $v.port | quote }}}
            # The pod name is a stable ordinal, so it is also the static group member id.
            - name: KAFKA_GROUP_INSTANCE_ID
              valueFrom:
                fieldRef: {fieldPath: metadata.name}
            - {name: KAFKA_ASSIGNOR, value: {{ $v.assignor }}}
            {{- if eq $root.Values.models.source "dir" }}
            - {name: FLOW_CLF_DIR, value: /bundles/flow-clf}
            - {name: FLOW_AE_DIR, value: /bundles/flow-ae}
            - {name: LOG_CLF_DIR, value: /bundles/log-clf}
            {{- end }}
          ports:
            - {name: http, containerPort: {{ $v.port }}}
          {{- include "sentinelstream.probes" (dict "path" "/healthz" "startupSeconds" 180) | nindent 10 }}
          {{- include "sentinelstream.containerSecurity" . | nindent 10 }}
          resources:
            {{- toYaml $v.resources | nindent 12 }}
          volumeMounts:
            - {name: model-cache, mountPath: /models}
            - {name: tmp, mountPath: /tmp}
            {{- if eq $root.Values.models.source "dir" }}
            - {name: bundles, mountPath: /bundles, readOnly: true}
            {{- end }}
      volumes:
        - {name: model-cache, emptyDir: {}}
        - {name: tmp, emptyDir: {}}
        {{- if eq $root.Values.models.source "dir" }}
        - name: bundles
          hostPath:
            path: {{ required "models.hostPath is needed with models.source=dir" $root.Values.models.hostPath }}
            type: Directory
        {{- end }}
{{- end }}
