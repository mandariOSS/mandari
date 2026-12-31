{{/*
Webprozess einer Rolle: Service und Deployment der Anwendung (Komponente app) und der Prozessrolle web-public
(Komponente web-public, Issue #1593, templates/web-public.yaml). Beide Rollen haben denselben Pod: Anwendung, davor
mit proxy.enabled der Webserver (templates/proxy.yaml), dieselbe Umgebung und dieselben Ablagen.
Parameter: root (Kontext des Charts), komponente, name (Service und Deployment), werte (replicas, resources,
nodeSelector, tolerations, affinity, wahlweise dbPoolMax), rolle (PROZESSROLLE, leer = web-app).
*/}}
{{- define "mandari.webRolle" -}}
{{- $root := .root -}}
{{- /* Was die Rolle selbst setzt, kommt nicht noch einmal aus app.extraEnv (keine doppelten Namen) */ -}}
{{- $ohne := list -}}
{{- if .rolle }}{{ $ohne = append $ohne "PROZESSROLLE" }}{{ end -}}
{{- if .werte.dbPoolMax }}{{ $ohne = append $ohne "DB_POOL_MAX" }}{{ end -}}
apiVersion: v1
kind: Service
metadata:
  name: {{ .name }}
  labels:
    {{- include "mandari.labels" $root | nindent 4 }}
    app.kubernetes.io/component: {{ .komponente }}
spec:
  type: {{ $root.Values.service.type }}
  ports:
    - port: {{ $root.Values.service.port }}
      # Mit proxy.enabled über den Webserver im Pod (Scanner-Sperre, Header), sonst direkt zur Anwendung
      targetPort: {{ ternary "proxy" "http" $root.Values.proxy.enabled }}
      protocol: TCP
      name: http
  selector:
    {{- include "mandari.selectorLabels" $root | nindent 4 }}
    app.kubernetes.io/component: {{ .komponente }}
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: {{ .name }}
  labels:
    {{- include "mandari.labels" $root | nindent 4 }}
    app.kubernetes.io/component: {{ .komponente }}
spec:
  replicas: {{ .werte.replicas }}
  selector:
    matchLabels:
      {{- include "mandari.selectorLabels" $root | nindent 6 }}
      app.kubernetes.io/component: {{ .komponente }}
  strategy:
    type: RollingUpdate
    rollingUpdate:
      maxUnavailable: 0
      maxSurge: 1
  template:
    metadata:
      labels:
        {{- include "mandari.selectorLabels" $root | nindent 8 }}
        app.kubernetes.io/component: {{ .komponente }}
      annotations:
        # Neustart, wenn sich Zugangsdaten oder die Regeln des Webservers ändern
        checksum/secret: {{ include (print $root.Template.BasePath "/secret.yaml") $root | sha256sum }}
        {{- if $root.Values.proxy.enabled }}
        checksum/proxy: {{ include (print $root.Template.BasePath "/proxy.yaml") $root | sha256sum }}
        {{- end }}
    spec:
      serviceAccountName: {{ include "mandari.serviceAccountName" $root }}
      {{- with $root.Values.image.pullSecrets }}
      imagePullSecrets:
        {{- toYaml . | nindent 8 }}
      {{- end }}
      securityContext:
        {{- toYaml $root.Values.podSecurityContext | nindent 8 }}
      {{- with (include "mandari.waitForSchema" $root | trim) }}
      initContainers:
        {{- . | nindent 8 }}
      {{- end }}
      containers:
        - name: mandari
          image: {{ include "mandari.appImage" $root | quote }}
          imagePullPolicy: {{ $root.Values.image.pullPolicy }}
          securityContext:
            {{- include "mandari.appSecurityContext" $root | nindent 12 }}
          env:
            {{- include "mandari.appEnvMit" (dict "root" $root "ocrMemoryLimitMb" $root.Values.files.ocrMemoryLimitMb "ohne" $ohne) | nindent 12 }}
            {{- with .rolle }}
            # Prozessrolle (apps/common/prozessrolle.py): nur die Adressen des Bürgerportals
            - name: PROZESSROLLE
              value: {{ . | quote }}
            {{- end }}
            {{- with .werte.dbPoolMax }}
            # Eigener Datenbank-Pool je Prozess (DB_POOL_MAX)
            - name: DB_POOL_MAX
              value: {{ . | quote }}
            {{- end }}
          {{- if $root.Values.app.extraEnvFromSecret }}
          envFrom:
            - secretRef:
                name: {{ $root.Values.app.extraEnvFromSecret }}
          {{- end }}
          ports:
            - name: http
              containerPort: 8000
              protocol: TCP
          volumeMounts:
            - name: media
              mountPath: /app/media
            - name: files
              mountPath: /app/files
            {{- include "mandari.tmpMount" $root | nindent 12 }}
          startupProbe:
            # Erster Start kann dauern (Datenbankverbindung, Caches)
            httpGet:
              path: /health/live/
              port: http
              # Der Kubelet fragt sonst mit der Pod-IP als Host an, die nicht in ALLOWED_HOSTS steht
              httpHeaders:
                - name: Host
                  value: localhost
            periodSeconds: 5
            failureThreshold: 60
          # Readiness prüft Datenbank, Redis, Elasticsearch und Speicher (Issue #231);
          # ein Ausfall nimmt den Pod aus dem Service, startet ihn aber nicht neu.
          readinessProbe:
            httpGet:
              path: /health/ready/
              port: http
              httpHeaders:
                - name: Host
                  value: localhost
            periodSeconds: 10
            timeoutSeconds: 5
          livenessProbe:
            httpGet:
              path: /health/live/
              port: http
              # Der Kubelet fragt sonst mit der Pod-IP als Host an, die nicht in ALLOWED_HOSTS steht
              httpHeaders:
                - name: Host
                  value: localhost
            periodSeconds: 20
            timeoutSeconds: 5
            failureThreshold: 3
          resources:
            {{- toYaml .werte.resources | nindent 12 }}
        {{- if $root.Values.proxy.enabled }}
        # Webserver vor der Anwendung (templates/proxy.yaml): Scanner-Sperre, Sicherheits-Header, Kompression,
        # mit proxy.fileAccel die Auslieferung der Dokumente aus der Ablage (nur lesend)
        - name: proxy
          image: {{ $root.Values.proxy.image | quote }}
          imagePullPolicy: {{ $root.Values.image.pullPolicy }}
          command: ["caddy", "run", "--config", "/etc/caddy/Caddyfile", "--adapter", "caddyfile"]
          securityContext:
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities:
              drop:
                - ALL
              # Das Programm im Image trägt die Datei-Capability cap_net_bind_service. Fehlt sie in der
              # Begrenzungsmenge, verweigert der Kern den Start ("operation not permitted"); genutzt wird sie nicht
              # (Port {{ $root.Values.proxy.port }}, kein Root).
              add:
                - NET_BIND_SERVICE
          env:
            # Caddy schreibt Zustand nach XDG_DATA_HOME und XDG_CONFIG_HOME; im Image gehören /data und /config root
            - name: XDG_DATA_HOME
              value: /tmp/caddy/data
            - name: XDG_CONFIG_HOME
              value: /tmp/caddy/config
          ports:
            - name: proxy
              containerPort: {{ $root.Values.proxy.port }}
              protocol: TCP
          volumeMounts:
            - name: proxy-config
              mountPath: /etc/caddy
              readOnly: true
            - name: proxy-tmp
              mountPath: /tmp
            {{- if $root.Values.proxy.fileAccel }}
            - name: files
              mountPath: /app/files
              readOnly: true
            {{- end }}
          readinessProbe:
            tcpSocket:
              port: proxy
            periodSeconds: 10
          livenessProbe:
            tcpSocket:
              port: proxy
            periodSeconds: 20
            failureThreshold: 3
          resources:
            {{- toYaml $root.Values.proxy.resources | nindent 12 }}
        {{- end }}
      volumes:
        - name: media
          persistentVolumeClaim:
            claimName: {{ include "mandari.fullname" $root }}-media
        - name: files
          persistentVolumeClaim:
            claimName: {{ include "mandari.fullname" $root }}-files
        {{- include "mandari.tmpVolume" $root | nindent 8 }}
        {{- if $root.Values.proxy.enabled }}
        - name: proxy-config
          configMap:
            name: {{ include "mandari.fullname" $root }}-proxy
        - name: proxy-tmp
          emptyDir: {}
        {{- end }}
      {{- with .werte.nodeSelector }}
      nodeSelector:
        {{- toYaml . | nindent 8 }}
      {{- end }}
      {{- with .werte.tolerations }}
      tolerations:
        {{- toYaml . | nindent 8 }}
      {{- end }}
      {{- with .werte.affinity }}
      affinity:
        {{- toYaml . | nindent 8 }}
      {{- end }}
{{- end -}}
