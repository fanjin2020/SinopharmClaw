{{/*
普通助行员为 Sinopharm 图。
*/}}

{{- define "sinopharm.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "sinopharm.fullname" -}}
{{- $name := default .Chart.Name .Values.nameOverride -}}
{{- printf "%s-%s" .Release.Name $name | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "sinopharm.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "sinopharm.labels" -}}
helm.sh/chart: {{ include "sinopharm.chart" . }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}

{{- define "sinopharm.selectorLabels" -}}
app.kubernetes.io/name: {{ include "sinopharm.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}

{{- define "sinopharm.namespace" -}}
{{- default .Release.Namespace .Values.namespace -}}
{{- end -}}

{{- define "sinopharm.imagePullSecrets" -}}
{{- with .Values.image.pullSecrets }}
imagePullSecrets:
{{- toYaml . | nindent 0 }}
{{- end }}
{{- end -}}

{{/* 完全合格图像回放三 Sinopharm 相片。
     当 `image.registry` 为空时，省略前缀，因此参考为 `deer-flow-gateway:latest`
     (local-image模式， imagePullPolicy: Never). */}}
{{- define "sinopharm.gatewayImage" -}}
{{- if .Values.production.enabled -}}
{{- include "sc.image" (dict "root" . "name" "gateway") -}}
{{- else -}}
{{- if .Values.image.registry -}}{{- printf "%s/%s:%s" .Values.image.registry .Values.image.gatewayImage .Values.image.tag -}}
{{- else -}}{{- printf "%s:%s" .Values.image.gatewayImage .Values.image.tag -}}{{- end -}}
{{- end -}}
{{- end -}}

{{- define "sinopharm.frontendImage" -}}
{{- if .Values.production.enabled -}}
{{- include "sc.image" (dict "root" . "name" "frontend") -}}
{{- else -}}
{{- if .Values.image.registry -}}{{- printf "%s/%s:%s" .Values.image.registry .Values.image.frontendImage .Values.image.tag -}}
{{- else -}}{{- printf "%s:%s" .Values.image.frontendImage .Values.image.tag -}}{{- end -}}
{{- end -}}
{{- end -}}

{{- define "sinopharm.provisionerImage" -}}
{{- if .Values.production.enabled -}}
{{- include "sc.image" (dict "root" . "name" "provisioner") -}}
{{- else -}}
{{- if .Values.image.registry -}}{{- printf "%s/%s:%s" .Values.image.registry .Values.image.provisionerImage .Values.image.tag -}}
{{- else -}}{{- printf "%s:%s" .Values.image.provisionerImage .Values.image.tag -}}{{- end -}}
{{- end -}}
{{- end -}}

{{- define "sinopharm.nginxImage" -}}
{{- if .Values.production.enabled -}}
{{- include "sc.image" (dict "root" . "name" "nginx") -}}
{{- else -}}
{{- printf "%s:%s" .Values.nginx.image.repository .Values.nginx.image.tag -}}
{{- end -}}
{{- end -}}

{{/* PVC. 鹿流家目录名称。 */}}
{{- define "sinopharm.homePVC" -}}
{{- printf "%s-home" (include "sinopharm.fullname" .) -}}
{{- end -}}

{{/* 秘密控股提供者/通道密钥的名称。 */}}
{{- define "sinopharm.providerSecret" -}}
{{- if .Values.existingSecret -}}{{- .Values.existingSecret -}}
{{- else -}}{{- printf "%s-provider" (include "sinopharm.fullname" .) -}}{{- end -}}
{{- end -}}

{{/* 秘密持有应用程序机密的名称 BETTER_AUTH_SECRET,
     SINOPHARM_INTERNAL_AUTH_TOKEN, AUTH_JWT_SECRET, PROVISIONER_API_KEY,
     SINOPHARM_CREDENTIALS_KEY).
     `existingAppSecret` 将每个消费者网关，
     前端，提供者)的分数放在用户管理的秘密上，并跳出生成的秘密;
     一定要携带 PROVISIONER_API_KEY 提供方被启
     用时， AUTH_JWT_SECRET 不止一个网关举个例子。 */}}
{{- define "sinopharm.appSecret" -}}
{{- if .Values.existingAppSecret -}}{{- .Values.existingAppSecret -}}
{{- else -}}{{- printf "%s-app" (include "sinopharm.fullname" .) -}}{{- end -}}
{{- end -}}

{{/* 当一个以上网关实例共享数据库时,“ true ”胜出。一个明显的布尔
     `gateway.multiInstance` -- -- 将其设定在以
     `kubectl scale` 或 HPA 缩放之前，后者在不升级的情况下改变复制
     数 Helm -- -- 否则它来自 `gateway.replicas`. */}}
{{- define "sinopharm.gatewayMultiInstance" -}}
{{- if kindIs "invalid" .Values.gateway.multiInstance -}}
{{- gt (int .Values.gateway.replicas) 1 -}}
{{- else -}}
{{- eq (toString .Values.gateway.multiInstance | lower) "true" -}}
{{- end -}}
{{- end -}}

{{/* PodDisruptionBudget minAvailable 作为
     Kubernetes 接受:正整数或百分比字符串如"50%". 取一个与
     `value` 的字节(原始值条目。未设置回1)和 `key` (值路径，在
     错误中命名). ) `int` 在"50%"上是0 -- -- 预算是保护
     无物 -- -- 所以 YAML 数字是整数，数字字符串从中变成一个数字。
     --set-string 成为整数， 引用百分比， 并且 0, “
     0%”, 超过100% 或其它任何内容都无法完成渲染。 任何非普
     通 Go 数字都会与 toString 字符串分支之前: Helm
     3.1.8.0 载重 YAML 数字为 json.Number,
     它的种类是"弦",但是什么 regexMatch 朋友否认真理,
     所以，未被推翻的默认否则
     会失败每一个多反演的释放。 */}}
{{- define "sinopharm.pdbMinAvailable" -}}
{{- $raw := .value -}}
{{- if kindIs "invalid" $raw -}}{{- $raw = 1 -}}{{- end -}}
{{- $hint := printf "%s must be a positive integer or a percentage such as \"50%%\" (got %v); a budget of 0 protects nothing, so set %s to false instead" .key $raw (replace ".minAvailable" ".enabled" .key) -}}
{{- if or (kindIs "float64" $raw) (kindIs "int64" $raw) (kindIs "int" $raw) -}}
{{- if or (lt (int $raw) 1) (ne (float64 (int $raw)) (float64 $raw)) -}}{{- fail $hint -}}{{- end -}}
{{- int $raw -}}
{{- else -}}
{{- $text := toString $raw -}}
{{- if regexMatch "^[0-9]+$" $text -}}
{{- if lt (atoi $text) 1 -}}{{- fail $hint -}}{{- end -}}
{{- atoi $text -}}
{{- else if regexMatch "^[0-9]+%$" $text -}}
{{- $percent := atoi (trimSuffix "%" $text) -}}
{{- if or (lt $percent 1) (gt $percent 100) -}}{{- fail $hint -}}{{- end -}}
{{- $text | quote -}}
{{- else -}}
{{- fail $hint -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{/* 邮递品名称 StatefulSet /服务。 */}}
{{- define "sinopharm.postgresFullname" -}}
{{- printf "%s-postgres" (include "sinopharm.fullname" .) -}}
{{- end -}}

{{/* 操作员管理后文件夹密钥的名称， 当图表拥有
     凭据时为空。 这是唯一编码优先链条的地方:
     databaseUrlSecret,"网关" DATABASE_URL,"
     StatefulSet " POSTGRES_PASSWORD 和"
     postgres-secret.yaml "使出闸都读了，所以此处增加的出处不能让他们不同意。

     `default` 而不是 `or`: `or` 即使有发病，
     `existingSecret: false` (或 `0` )
     也会使字形名称" false ". 链条 `default`
     保持了旧的如果/else-if的真伪并产生出任何发病值的空弦。 */}}
{{- define "sinopharm.databaseUserSecret" -}}
{{- .Values.postgresql.external.existingSecret | default .Values.postgresql.existingSecret | default "" -}}
{{- end -}}

{{/* 密控 DATABASE_URL 的名称(
     以及捆绑模式中的后置密码)。 分辨率命令:
       1. postgresql.external.existingSecret (用户管理， key=database-url) (中文(简体) ).
       2. postgresql.existingSecret (用户管理，捆绑的图像)
       3. 图表管理的秘密 `<release>-postgres`
     仅此图表创建了 #3; #1/#2 已经存在。 */}}
{{- define "sinopharm.databaseUrlSecret" -}}
{{- include "sinopharm.databaseUserSecret" . | default (include "sinopharm.postgresFullname" .) -}}
{{- end -}}

{{/* 复刻 StatefulSet /服务名称。 */}}
{{- define "sinopharm.redisFullname" -}}
{{- printf "%s-redis" (include "sinopharm.fullname" .) -}}
{{- end -}}

{{/* 密件持有再分流-桥 URL (密件 `redis-url`,加上被
     捆绑的密码时的 `redis-password` )名称。 分辨率:
       1. redis.external.existingSecret (用户管理， key=redis-url) (中文(简体) ).
       2. redis.existingSecret (用户管理，捆绑的图像)
       3. 图表管理的秘密 `<release>-redis`
     仅此图表创建了 #3; #1/#2 已经存在。 */}}
{{- define "sinopharm.redisUrlSecret" -}}
{{- include "sinopharm.redisUserSecret" . | default (include "sinopharm.redisFullname" .) -}}
{{- end -}}

{{/* 操作员管理的名称 rediscree, 或当图表拥有凭
     据时为空。 只有图表管理的秘密由本图表创建， 只有
     AUTH 密码在渲染时已知—— 一个用户管理的秘密可能携带
     也可能携带或不携带 `redis-password`.

     与 databaseUserSecret 相同的真理规则是: `default` (不是
     `or` )所以一个发作 `existingSecret` 产生一个空字符串来代替字面名。
     "false". */}}
{{- define "sinopharm.redisUserSecret" -}}
{{- .Values.redis.external.existingSecret | default .Values.redis.existingSecret | default "" -}}
{{- end -}}

{{/* 捆绑的再分解容器的参数。 密码只有用户管理的秘密运行时才能知道，
     所以容器从该秘密中读取 `redis-password`, 并且只
     有在值为非空时才能启用 AUTH。 这保留了 `redis-url`
     -only ) 无自动模式的秘密而不是启动失败， 并且保持了
     stale `redis.auth.password` 的胜利。
     用户管理的秘密 values.yaml 将它记录为忽略。 */}}
{{- define "sinopharm.redisServerArgs" -}}
{{- if include "sinopharm.redisUserSecret" . -}}
if [ -n "$REDIS_PASSWORD" ]; then exec redis-server --appendonly yes --requirepass "$REDIS_PASSWORD"; fi; exec redis-server --appendonly yes
{{- else if .Values.redis.auth.password -}}
exec redis-server --appendonly yes --requirepass "$REDIS_PASSWORD"
{{- else -}}
exec redis-server --appendonly yes
{{- end -}}
{{- end -}}

{{/* 捆绑的再分解容器的准备/活性命令。 Mirrors
     redisServerArgs 所以当服务器有密码时，探测器就能够准确
     认证——否则的话，一个受密码保护的服务器会报告自己是不健康的。 */}}
{{- define "sinopharm.redisPingCommand" -}}
{{- if include "sinopharm.redisUserSecret" . -}}
if [ -n "$REDIS_PASSWORD" ]; then redis-cli --no-auth-warning -a "$REDIS_PASSWORD" ping; else redis-cli ping; fi
{{- else if .Values.redis.auth.password -}}
redis-cli --no-auth-warning -a "$REDIS_PASSWORD" ping
{{- else -}}
redis-cli ping
{{- end -}}
{{- end -}}

{{/* 是否配置了任何再分流-桥后端(被捆绑
     StatefulSet,外部 URL,或用户管
     理的秘密). 驱动网关部署中的嵌入式注入。 */}}
{{- define "sinopharm.redisConfigured" -}}
{{- or .Values.redis.enabled .Values.redis.external.redisUrl (include "sinopharm.redisUserSecret" .) -}}
{{- end -}}

{{/* SHA256 的检查和 ConfigMaps。 挂上这些作为
     cock-template 注释的检查和 ConfigMaps: subPath
     挂上， do NOT 接收实时更新， 因此， `helm upgrade`
     只需更改 a ConfigMap 就可以在 stale 配置上留
     下被子。 检查和符号的注释会改变 rob 的光谱， 从而触发滚动重启。 */}}
{{- define "sinopharm.configChecksum" -}}
{{- include (print $.Template.BasePath "/configmap-config.yaml") . | sha256sum -}}
{{- end -}}

{{- define "sinopharm.extensionsChecksum" -}}
{{- include (print $.Template.BasePath "/configmap-extensions.yaml") . | sha256sum -}}
{{- end -}}

{{- define "sinopharm.nginxChecksum" -}}
{{- include (print $.Template.BasePath "/configmap-nginx.yaml") . | sha256sum -}}
{{- end -}}

{{/* 将一个用于安全插值的字符串编码为 URL 用户info(密码)段的 DSN.
     Sprig缺少urlqueryescape, regexReplaceAllLiteral
     将 `replacement` 作为正则模板处理，其字符如
     `[`, `]`, `?` 等——所以我们链条平原 `replace` 调用。
     代码 `%` 首先是为了避免对其他字符的百分数信号进
     行双编码。它覆盖了 URL - DB 密码可能包含
     的特殊字符 `@: / #? % [ ]` 和空格。 */}}
{{- define "sinopharm.urlEscape" -}}
{{- $s := . -}}
{{- $s = replace "%" "%25" $s -}}
{{- $s = replace "@" "%40" $s -}}
{{- $s = replace ":" "%3A" $s -}}
{{- $s = replace "/" "%2F" $s -}}
{{- $s = replace "#" "%23" $s -}}
{{- $s = replace "?" "%3F" $s -}}
{{- $s = replace "[" "%5B" $s -}}
{{- $s = replace "]" "%5D" $s -}}
{{- $s = replace " " "%20" $s -}}
{{- $s -}}
{{- end -}}

{{/* 生产环境绝不回退到可变标签。 */}}
{{- define "sc.image" -}}
{{- $ref := (index .root.Values.production.images .name | default "") -}}
{{- if not (regexMatch "^[^[:space:]@]+@sha256:[a-f0-9]{64}$" $ref) -}}
{{- fail (printf "请为 production.images.%s 指定镜像及 SHA256 摘要" .name) -}}
{{- end -}}
{{- $ref -}}
{{- end -}}
