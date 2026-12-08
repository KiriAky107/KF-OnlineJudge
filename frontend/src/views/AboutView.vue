<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, shallowRef } from 'vue'
import PageHeading from '../components/PageHeading.vue'
import PanelCard from '../components/PanelCard.vue'
import JudgementStatus from '../components/JudgementStatus.vue'
import UiIcon from '../components/UiIcon.vue'
import { useSiteTheme } from '../composables/useSiteTheme'
import { siteName } from '../composables/useSiteBranding'
import { t } from '../i18n'
import { languageLabels } from '../composables/useCodeDraft'
import { createEditorHighlighter, editorLanguage } from '../lib/editorHighlighting'

const selected = ref<'c' | 'cpp' | 'python' | 'java'>('cpp')

const languages = {
  c: {
    profile: 'GNU C · C17',
    file: 'main.c',
    note: '从 main 函数开始执行，支持标准 C17 库。',
    code: '#include <stdio.h>\n\nint main(void) {\n    int a, b;\n    scanf("%d %d", &a, &b);\n    printf("%d\\n", a + b);\n    return 0;\n}\n',
  },
  cpp: {
    profile: 'GNU C++ · C++20',
    file: 'main.cpp',
    note: '从 main 函数开始执行，可使用 C++20 标准库。',
    code: '#include <iostream>\nusing namespace std;\n\nint main() {\n    int a, b;\n    cin >> a >> b;\n    cout << a + b << endl;\n    return 0;\n}\n',
  },
  python: {
    profile: 'CPython 3.13.16',
    file: 'main.py',
    note: '单文件程序，提交前先执行语法检查，可使用 Python 标准库。',
    code: 'import sys\n\na, b = map(int, sys.stdin.read().split())\nprint(a + b)\n',
  },
  java: {
    profile: 'OpenJDK 21',
    file: 'Main.java',
    note: '使用默认包，主类名固定为 Main。',
    code: 'import java.util.Scanner;\n\npublic class Main {\n    public static void main(String[] args) {\n        Scanner in = new Scanner(System.in);\n        int a = in.nextInt();\n        int b = in.nextInt();\n        System.out.println(a + b);\n    }\n}\n',
  },
} as const

const current = computed(() => languages[selected.value])
const { theme } = useSiteTheme()
const highlighter = shallowRef<Awaited<ReturnType<typeof createEditorHighlighter>>>()
const highlighted = computed(
  () =>
    highlighter.value?.codeToTokens(current.value.code, {
      lang: editorLanguage(selected.value),
      theme: theme.value === 'dark' ? 'github-dark' : 'github-light',
    }).tokens,
)

let alive = true
onMounted(async () => {
  try {
    const value = await createEditorHighlighter()
    if (alive) highlighter.value = value
    else value.dispose()
  } catch {
    // The example remains readable as plain text.
  }
})
onBeforeUnmount(() => {
  alive = false
  highlighter.value?.dispose()
})

const judgeModes = [
  {
    badge: 'Standard',
    title: '标准评测',
    description: '将选手输出与标准答案逐字节比对（支持标准 IO 与指定文件名的文件 IO）。',
  },
  {
    badge: 'Special Judge',
    title: '特判（SPJ）',
    description:
      '内置官方 testlib.h，适用于多解、浮点误差容忍与 OI 部分分评分，在独立只读沙箱内运行校验器。',
  },
  {
    badge: 'Interactive',
    title: '交互判题',
    description:
      '选手程序与交互器在两个沙箱间实时通信。每次输出后请刷新缓冲区。在线自测可查看交互通信记录。',
  },
  {
    badge: 'Strategies',
    title: '评测策略与智能调度',
    description:
      '支持全部评测与遇错止评（顺序评测）、只读额外文件注入与分语言代码模板；集群按 P0（自测）> P1（比赛）> P2（普通）> P3（重测）四级优先级与防饥饿配额公平调度。',
  },
] as const

const verdicts = [
  ['accepted', '通过了本次评测的全部用例。'],
  ['wrong_answer', '输出与预期答案不一致，或未通过特判/交互校验。'],
  ['presentation_error', '输出内容一致，但空格、制表符或换行格式不同，或校验器报告格式错误。'],
  ['compilation_error', '编译或语法检查失败，详情页会显示编译器诊断信息。'],
  ['runtime_error', '程序异常退出（如越界、除零、未捕获异常等）。'],
  ['time_limit_exceeded', '程序运行超过题目时间限制或交互静默超时。'],
  ['memory_limit_exceeded', '程序使用的内存超过题目限制。'],
  ['output_limit_exceeded', '程序输出或交互通信流量超过允许上限。'],
  ['cancelled', '本次评测已取消或停止。'],
  ['system_error', '评测服务或特判/交互器执行异常，可稍后重试或联系管理员。'],
] as const

const phases = [
  ['queued', '提交已接收，正在等待判题节点执行。'],
  ['compiling', '正在独立沙箱中执行编译或语法检查。'],
  ['running', '程序正在运行测试用例，页面会自动更新进度与结果。'],
] as const
</script>

<template>
  <PageHeading
    class="about-heading"
    :title="t('简介')"
    :description="t('在 {0} 完成算法刷题、在线评测、竞赛训练与 AI 辅助学习。', siteName)"
  >
    <RouterLink class="el-button el-button--primary" to="/problems">
      <UiIcon name="problems" /> {{ t('浏览题库') }}
    </RouterLink>
    <RouterLink class="el-button" to="/trainings">
      <UiIcon name="trainings" /> {{ t('查看训练集') }}
    </RouterLink>
    <RouterLink class="el-button" to="/contests">
      <UiIcon name="contests" /> {{ t('进入比赛') }}
    </RouterLink>
  </PageHeading>

  <div class="about-guide">
    <div class="guide-overview">
      <PanelCard :title="t('刷题、训练与竞赛')" icon="problems">
        <ol class="guide-steps">
          <li>
            <strong>{{ t('选题与编写') }}</strong>
            <span>{{
              t(
                '从题库打开结构化题面（支持 Markdown 与 KaTeX 公式），按语言自动载入题目模板并在 Monaco 工作区编写代码。',
              )
            }}</span>
          </li>
          <li>
            <strong>{{ t('自测与提交') }}</strong>
            <span>{{
              t(
                '普通题与特判题可用公开样例或自定义输入自测，交互题可提供交互器输入并查看通信记录。提交后可查看各测试点的判定、耗时、内存和校验反馈。',
              )
            }}</span>
          </li>
          <li>
            <strong>{{ t('题单与笔记') }}</strong>
            <span>{{
              t(
                '按官方训练集、团队训练集或个人计划推进刷题进度，随时在题目侧栏记录思路与边界笔记。',
              )
            }}</span>
          </li>
          <li>
            <strong>{{ t('个人赛与 ACM 团队赛') }}</strong>
            <span>{{
              t(
                '支持个人参赛与队长一键替全队报名的 ACM 团队赛，实时更新赛时榜单并维护个人与团队双轨 Rating 排名。',
              )
            }}</span>
          </li>
        </ol>
      </PanelCard>

      <PanelCard :title="t('学习助手与 MCP 工具')" icon="assistant">
        <template #actions>
          <RouterLink class="el-button el-button--small" to="/trainings/assistant">{{
            t('打开助手')
          }}</RouterLink>
        </template>
        <ul class="guide-steps">
          <li>
            <strong>{{ t('多轮上下文感知') }}</strong>
            <span>{{
              t(
                '自动识别当前所在题面与页面上下文，并在同一会话中持续保留已读取的题目与提交信息，支持连贯追问。',
              )
            }}</span>
          </li>
          <li>
            <strong>{{ t('按需只读 MCP 工具') }}</strong>
            <span>{{
              t(
                '助手可按需安全调用只读工具检索题面、样例、最近提交、个人笔记与训练进度，并支持管理员扩展只读外部 MCP 服务。',
              )
            }}</span>
          </li>
          <li>
            <strong>{{ t('对话式创建训练集') }}</strong>
            <span>{{
              t('在学习助手中描述知识点、难度与题量，审阅生成的题单草案后即可一键创建专属训练集。')
            }}</span>
          </li>
          <li>
            <strong>{{ t('赛时自动锁定') }}</strong>
            <span>{{
              t(
                '报名并进入进行中的比赛后，学习助手与相关入口将自动锁定以确保竞赛公平，比赛结束后自动恢复。',
              )
            }}</span>
          </li>
        </ul>
      </PanelCard>
    </div>

    <PanelCard :title="t('评测模式与判题能力')" icon="submissions">
      <div class="mode-grid">
        <article v-for="item in judgeModes" :key="item.badge" class="mode-item">
          <div class="mode-head">
            <span class="tag">{{ item.badge }}</span>
            <h3>{{ t(item.title) }}</h3>
          </div>
          <p>{{ t(item.description) }}</p>
        </article>
      </div>
    </PanelCard>

    <div class="guide-reference">
      <PanelCard :title="t('编译器与例题')" icon="document">
        <el-tabs v-model="selected" :aria-label="t('示例语言')">
          <el-tab-pane
            v-for="(_, language) in languages"
            :key="language"
            :label="languageLabels[language]"
            :name="language"
          />
        </el-tabs>
        <div class="profile-row">
          <strong>{{ current.profile }}</strong>
          <code class="tag">{{ current.file }}</code>
        </div>
        <p class="small muted">
          {{ t(current.note) }} {{ t('具体时间与内存限额可在题目工作区顶部查看。') }}
        </p>
        <div class="about-example">
          <h3>A + B</h3>
          <p>{{ t('读入两个整数，输出它们的和。') }}</p>
          <div class="about-samples">
            <div>
              <h4>{{ t('样例输入') }}</h4>
              <pre class="sample-block">1 2</pre>
            </div>
            <div>
              <h4>{{ t('样例输出') }}</h4>
              <pre class="sample-block">3</pre>
            </div>
          </div>
          <pre
            v-if="highlighted"
            class="sample-block about-code"
          ><code><span v-for="(line, index) in highlighted" :key="index"><span v-for="(token, tokenIndex) in line" :key="tokenIndex" :style="{ color: token.color }">{{ token.content }}</span>{{ '\n' }}</span></code></pre>
          <pre v-else class="sample-block about-code">{{ current.code }}</pre>
        </div>
        <p class="small muted">
          {{
            t(
              '标准 IO 题从标准输入读取并向标准输出写答案；文件 IO 题请按题面要求读写指定文件名。交互题请在每次输出后刷新输出缓冲（如',
            )
          }}
          <code>fflush(stdout)</code> / <code>std::endl</code> / <code>flush=True</code
          >{{ t('）。') }}
        </p>
      </PanelCard>

      <PanelCard :title="t('评测状态说明')" icon="submissions">
        <dl class="guide-statuses">
          <div v-for="[state, description] in phases" :key="state">
            <dt><JudgementStatus :state="state" :verdict="null" /></dt>
            <dd>{{ t(description) }}</dd>
          </div>
          <div v-for="[verdict, description] in verdicts" :key="verdict">
            <dt><JudgementStatus state="finished" :verdict="verdict" /></dt>
            <dd>{{ t(description) }}</dd>
          </div>
        </dl>
      </PanelCard>
    </div>
  </div>
</template>

<style scoped>
.about-heading :deep(.page-heading-actions) {
  flex-wrap: wrap;
}
.about-guide,
.guide-overview,
.guide-reference {
  display: grid;
  gap: 1rem;
  min-width: 0;
}
.guide-overview,
.guide-reference {
  grid-template-columns: repeat(2, minmax(0, 1fr));
}
.guide-overview > .panel,
.guide-reference > .panel {
  min-width: 0;
}
.guide-steps {
  margin: 0;
  padding-inline-start: 1.25rem;
  color: var(--secondary-ink);
  line-height: 1.65;
}
.guide-steps li + li {
  margin-top: 0.6rem;
}
.guide-steps strong {
  display: block;
  color: var(--strong-ink);
}
.mode-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 0.9rem;
}
.mode-item {
  padding: 0.9rem 1rem;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--surface);
}
.mode-head {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 0.55rem;
  margin-bottom: 0.45rem;
}
.mode-head h3 {
  margin: 0;
  font-size: 0.95rem;
  color: var(--strong-ink);
}
.mode-item p {
  margin: 0;
  color: var(--secondary-ink);
  font-size: 0.875rem;
  line-height: 1.6;
}
.profile-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 0.6rem;
  margin-bottom: 0.35rem;
}
.about-example {
  display: grid;
  gap: 0.5rem;
  margin-block: 1rem;
}
.about-example h3,
.about-samples h4 {
  margin: 0;
}
.about-samples {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 0.75rem;
}
.about-samples h4 {
  color: var(--strong-ink);
  font-size: 0.875rem;
}
.about-code {
  margin-top: 0.3rem;
  overflow: auto;
}
.guide-statuses {
  margin: 0;
}
.guide-statuses > div {
  display: grid;
  grid-template-columns: minmax(9.5rem, auto) minmax(0, 1fr);
  align-items: baseline;
  gap: 0.75rem;
  padding-block: 0.52rem;
}
.guide-statuses > div + div {
  border-top: 1px solid var(--line);
}
.guide-statuses dd {
  margin: 0;
  color: var(--secondary-ink);
  font-size: 0.85rem;
}
@media (max-width: 850px) {
  .guide-overview,
  .guide-reference,
  .mode-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}
@media (max-width: 420px) {
  .guide-statuses > div {
    grid-template-columns: minmax(0, 1fr);
    gap: 0.25rem;
  }
}
</style>
