<script setup lang="ts">
import { computed } from 'vue'
import PageHeading from '../components/PageHeading.vue'
import PanelCard from '../components/PanelCard.vue'
import { usePlatformHealth } from '../composables/usePlatformHealth'
import { t } from '../i18n'

const { state, version, refresh } = usePlatformHealth()
const statusMessages = {
  loading: '正在检查',
  connected: 'API 已连接',
  unavailable: 'API 暂未连接',
} as const
const status = computed(() => t(statusMessages[state.value]))

const repository = 'https://github.com/KiriAky107/KF-OnlineJudge'

const stack = [
  {
    name: '前端工作台',
    tools: 'Vue 3 · TypeScript · Vite · Element Plus',
    text: 'Blueprint 亮/暗双主题、Monaco 代码编辑器、分栏 Markdown/KaTeX 题面编辑、Shiki 语法高亮与 OpenAPI 生成类型。',
  },
  {
    name: '平台后端（模块化单体）',
    tools: 'Python 3.13 · FastAPI · SQLAlchemy · Alembic · PostgreSQL',
    text: '业务域通过 public.py 边界解耦，涵盖版本化题库、HOJ/FPS 题目导入导出、ACM 团队赛与双轨 Rating、批量重测 Outbox 与多协议加密 LLM/MCP 网关。',
  },
  {
    name: '评测引擎与分布式集群',
    tools: 'Rust · kf-coordinator · kf-worker · kf-sandbox',
    text: '支持多节点注册与心跳治理、优雅排空（Drain）与租约故障转移；Linux 隔离沙箱支持标准/文件 IO、内置 testlib.h 的 SPJ 编译缓存、双沙箱全双工交互判题、遇错止评与只读额外文件注入。',
  },
  {
    name: '缓存、消息队列与智能调度',
    tools: 'Redis 7 · RabbitMQ · OpenAPI · JSON Schema (judging_v2)',
    text: 'Redis 提供热点短 TTL 缓存与事务失效、Lua 滑动窗口分布式限流及分布式锁（支持无 Redis 优雅降级）；RabbitMQ 与 Coordinator 协同实现 P0–P3 四级优先级、防饥饿公平配额、能力路由与指数退避/死信隔离。',
  },
] as const

const capabilities = [
  {
    title: '沙箱安全与判题隔离',
    text: '编译与运行分阶段隔离，无网络访问、独立只读数据挂载、严格 CPU/墙钟/内存/PID 限额与零僵尸进程回收。',
  },
  {
    title: '分布式调度与高可用治理',
    text: '支持多 Worker 横向扩展、按语言与 SPJ/Interactive 能力路由、单用户公平配额与批量重测自动让路，以及节点失联自动重派与死信审计。',
  },
  {
    title: '可控 AI 与只读 MCP',
    text: '支持 OpenAI / Anthropic 多协议加密接入、按需只读 MCP 工具调用与赛时强制锁定，兼顾学习效率与竞赛公平。',
  },
] as const

const documents = [
  { title: '项目说明', path: '/blob/main/README.md', text: '工程目录、本地启动与统一检查命令' },
  { title: '部署说明', path: '/blob/main/deploy/README.md', text: '生产容器与原生判题机部署指引' },
  {
    title: '判题引擎',
    path: '/blob/main/judge/README.md',
    text: 'Rust 沙箱、SPJ/交互执行与调度架构',
  },
  { title: '接口契约', path: '/tree/main/contracts', text: 'OpenAPI 规范、judging_v2 与共享样例' },
] as const
</script>

<template>
  <PageHeading
    :title="t('开发者')"
    eyebrow="BUILD KF ONLINEJUDGE"
    :description="t('了解平台技术架构、跨服务契约与工程实践，查阅文档或参与贡献。')"
  />

  <div class="developer-grid">
    <div class="developer-side">
      <PanelCard :title="t('技术栈与架构分层')" icon="settings">
        <div class="stack-list">
          <article v-for="item in stack" :key="item.name">
            <h3>{{ t(item.name) }}</h3>
            <strong>{{ item.tools }}</strong>
            <p>{{ t(item.text) }}</p>
          </article>
        </div>
      </PanelCard>

      <PanelCard :title="t('核心工程特性')" icon="submissions">
        <div class="capability-list">
          <article v-for="item in capabilities" :key="item.title">
            <h3>{{ t(item.title) }}</h3>
            <p>{{ t(item.text) }}</p>
          </article>
        </div>
      </PanelCard>
    </div>

    <div class="developer-side">
      <PanelCard :title="t('源码与文档')" icon="document">
        <a class="repository-link" :href="repository" target="_blank" rel="noopener noreferrer"
          >KiriAky107 / KF-OnlineJudge ↗</a
        >
        <div class="document-list">
          <a
            v-for="item in documents"
            :key="item.path"
            :href="repository + item.path"
            target="_blank"
            rel="noopener noreferrer"
            ><strong>{{ t(item.title) }} ↗</strong><span>{{ t(item.text) }}</span></a
          >
        </div>
      </PanelCard>

      <PanelCard id="system" :title="t('系统状态')" icon="monitor">
        <div class="service-row">
          <div>
            <h3>
              {{ t('平台 API') }}
              <el-tag :type="state === 'connected' ? 'success' : 'info'" effect="plain">{{
                status
              }}</el-tag>
            </h3>
            <p v-if="version && state === 'connected'" class="version-line">
              {{ t('版本 {0}', version) }}
            </p>
            <p class="developer-copy">{{ t('实时检测后端 API 服务健康状态与当前运行版本。') }}</p>
          </div>
          <el-button :loading="state === 'loading'" @click="refresh">{{ t('重新检查') }}</el-button>
        </div>
      </PanelCard>

      <PanelCard :title="t('参与贡献')" icon="connection">
        <p class="developer-copy">
          {{
            t(
              '提交缺陷反馈时，请附上复现步骤、预期行为与实际结果。代码变更请通过 Pull Request 提交，并按受影响模块运行',
            )
          }}
          <code>make check-backend</code>{{ t('、') }}<code>make check-judge</code>{{ t('、')
          }}<code>make check-frontend</code> {{ t('与') }} <code>make architecture</code
          >{{ t('（涉及协议变更时同步运行') }} <code>make contracts</code>{{ t('）。') }}
        </p>
        <div class="contribution-links">
          <a :href="repository + '/issues'" target="_blank" rel="noopener noreferrer"
            >{{ t('反馈问题') }} ↗</a
          >
          <a :href="repository + '/pulls'" target="_blank" rel="noopener noreferrer"
            >{{ t('查看 Pull Requests') }} ↗</a
          >
        </div>
      </PanelCard>
    </div>
  </div>
</template>

<style scoped>
.developer-grid {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
  gap: 20px;
  align-items: start;
}
.developer-side {
  display: grid;
  gap: 20px;
}
.stack-list,
.capability-list {
  display: grid;
  gap: 18px;
}
h3 {
  font-size: 14px;
  margin: 0 0 6px;
  color: var(--strong-ink);
}
.stack-list strong {
  color: var(--blue);
  font-size: 13px;
  font-weight: 600;
}
.stack-list p,
.capability-list p,
.developer-copy {
  color: var(--secondary-ink);
  line-height: 1.75;
  margin: 6px 0 0;
  font-size: 13px;
}
.version-line {
  margin: 4px 0 0;
  font-size: 13px;
  color: var(--strong-ink);
  font-weight: 500;
}
.service-row {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  flex-wrap: wrap;
  gap: 16px;
}
.repository-link {
  display: block;
  padding: 14px 16px;
  border-radius: 8px;
  background: var(--accent-bg);
  color: var(--blue);
  font-weight: 600;
}
.document-list {
  margin-top: 12px;
  display: grid;
}
.document-list a {
  display: grid;
  gap: 4px;
  padding: 12px 0;
  border-bottom: 1px solid var(--line);
}
.document-list a:last-child {
  border-bottom: none;
  padding-bottom: 0;
}
.document-list strong {
  color: var(--strong-ink);
  font-size: 14px;
}
.document-list span {
  color: var(--secondary-ink);
  font-size: 13px;
}
.contribution-links {
  display: flex;
  flex-wrap: wrap;
  gap: 20px;
  margin-top: 16px;
  color: var(--blue);
  font-weight: 500;
}
#system {
  scroll-margin-top: 95px;
}
@media (max-width: 850px) {
  .developer-grid {
    grid-template-columns: 1fr;
  }
}
</style>
