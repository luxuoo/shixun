<template>
  <div class="task-detail-container">
    <n-spin :show="loading">
      <!-- 任务头部 -->
      <n-card style="margin-bottom: 24px;">
        <div class="task-header-content">
          <div style="flex: 1; min-width: 0;">
            <n-space align="center" style="margin-bottom: 12px;" :size="8">
              <n-tag :type="getCategoryType(task.category)">{{ task.category || '未分类' }}</n-tag>
              <n-tag :type="getDifficultyType(task.difficulty)">{{ task.difficulty }}星难度</n-tag>
            </n-space>
            <h2 style="margin: 0 0 8px 0;">{{ task.title }}</h2>
            <p style="color: var(--t2); margin: 0;">{{ task.description }}</p>
            <n-space style="margin-top: 16px;" :size="16">
              <n-statistic label="总步骤" :value="task.total_steps" />
              <n-statistic label="预计时长" :value="task.estimated_hours || '未知'" suffix="小时" />
              <n-statistic label="当前进度" :value="currentStep" :suffix="`/ ${task.total_steps}`" />
              <n-tag v-if="task.due_at" :type="submissionClosed ? 'error' : isOverdue ? 'warning' : 'default'">
                截止 {{ formatDueAt(task.due_at) }}{{ submissionClosed ? ' · 不允许迟交' : isOverdue ? ` · 迟交扣 ${task.late_penalty}%` : '' }}
              </n-tag>
            </n-space>
          </div>
        </div>
      </n-card>

      <!-- 步骤导航和内容 - 移动端堆叠 -->
      <div class="detail-layout">
        <!-- 左侧步骤导航 -->
        <div class="step-nav-panel">
          <n-card title="步骤导航" :style="isMobile ? {} : { position: 'sticky', top: '24px' }">
            <!-- 移动端用横向步骤条 -->
            <n-steps v-if="isMobile" :current="currentStep" :status="stepStatus" size="small">
              <n-step
                v-for="step in steps"
                :key="step.id"
                :title="`步骤${step.step_order}`"
                @click="selectStep(step)"
                style="cursor: pointer;"
              />
            </n-steps>
            <!-- 桌面端用纵向步骤条 -->
            <n-steps v-else vertical :current="currentStep" :status="stepStatus">
              <n-step
                v-for="step in steps"
                :key="step.id"
                :title="step.title"
                :description="`步骤 ${step.step_order}`"
                @click="selectStep(step)"
                style="cursor: pointer;"
              />
            </n-steps>
          </n-card>
        </div>

        <!-- 右侧内容区 -->
        <div class="content-panel">
          <!-- 当前步骤详情 -->
          <n-card v-if="currentStepData" :title="`步骤 ${currentStepData.step_order}: ${currentStepData.title}`" style="margin-bottom: 16px;">
            <n-space vertical :size="16">
              <div>
                <h4 style="margin: 0 0 8px 0;">步骤说明</h4>
                <p style="color: var(--t2); margin: 0; white-space: pre-wrap;">{{ currentStepData.description }}</p>
              </div>
              <div v-if="currentStepData.requirements">
                <h4 style="margin: 0 0 8px 0;">具体要求</h4>
                <n-card embedded>
                  <p style="margin: 0; white-space: pre-wrap;">{{ currentStepData.requirements }}</p>
                </n-card>
              </div>
              <div v-if="currentStepData.expected_output">
                <h4 style="margin: 0 0 8px 0;">预期输出</h4>
                <n-card embedded>
                  <p style="margin: 0; white-space: pre-wrap;">{{ currentStepData.expected_output }}</p>
                </n-card>
              </div>
            </n-space>
          </n-card>

          <!-- 代码编辑器 -->
          <n-card title="代码编辑器" style="margin-bottom: 16px;">
            <div ref="editorContainer" :style="{ height: isMobile ? '300px' : '400px', border: '1px solid var(--line)', borderRadius: '8px', overflow: 'hidden' }"></div>
            <div class="editor-actions">
              <n-space :size="8">
                <n-button @click="resetCode" size="small">重置代码</n-button>
              </n-space>
              <n-space :size="8">
                <n-button type="info" @click="openAiChat" :disabled="!aiChatEnabled" :title="aiChatEnabled ? '打开 AI 助手' : 'AI 对话功能已被管理员禁用'" size="small">
                  AI 助手
                </n-button>
                <n-button type="primary" @click="submitCode" :loading="submitting" :disabled="submissionClosed" size="small">
                  {{ submissionClosed ? '已截止' : '提交代码' }}
                </n-button>
              </n-space>
            </div>
          </n-card>

          <!-- 提交记录 -->
          <n-card title="提交记录">
            <n-data-table
              :columns="submissionColumns"
              :data="submissions"
              :bordered="false"
              :scroll-x="600"
            />
          </n-card>
        </div>
      </div>
    </n-spin>

    <!-- AI 助手弹窗 -->
    <n-modal v-model:show="showAiModal" preset="card" title="AI 助手" :style="{ width: isMobile ? '95vw' : '840px' }">
      <n-space vertical :size="16">
        <!-- AI 对话区 -->
        <div class="ai-chat-area" ref="chatArea">
          <div v-for="(msg, index) in aiMessages" :key="index" :class="['chat-msg', msg.role]">
            <div class="chat-avatar">
              <n-icon v-if="msg.role === 'ai'" size="20" color="var(--indigo-fg)"><svg viewBox="0 0 24 24"><path fill="currentColor" d="M12 2C6.48 2 2 6.48 2 12s4.48 10 10 10 10-4.48 10-10S17.52 2 12 2zm1 17h-2v-2h2v2zm2.07-7.75l-.9.92C13.45 12.9 13 13.5 13 15h-2v-.5c0-1.1.45-2.1 1.17-2.83l1.24-1.26c.37-.36.59-.86.59-1.41 0-1.1-.9-2-2-2s-2 .9-2 2H8c0-2.21 1.79-4 4-4s4 1.79 4 4c0 .88-.36 1.68-.93 2.25z"/></svg></n-icon>
              <n-icon v-else size="20" color="#fff"><svg viewBox="0 0 24 24"><path fill="currentColor" d="M12 12c2.21 0 4-1.79 4-4s-1.79-4-4-4-4 1.79-4 4 1.79 4 4 4zm0 2c-2.67 0-8 1.34-8 4v2h16v-2c0-2.66-5.33-4-8-4z"/></svg></n-icon>
            </div>
            <div class="chat-bubble" :class="msg.role">
              <div v-if="msg.role === 'ai'" class="markdown-body" v-html="renderMarkdown(msg.content)"></div>
              <div v-else style="white-space: pre-wrap; word-break: break-word;">{{ msg.content }}</div>
            </div>
          </div>

          <!-- AI 加载气泡 -->
          <div v-if="isAiTyping" class="chat-msg ai">
            <div class="chat-avatar">
              <n-icon size="20" color="var(--indigo-fg)"><svg viewBox="0 0 24 24"><path fill="currentColor" d="M12 2C6.48 2 2 6.48 2 12s4.48 10 10 10 10-4.48 10-10S17.52 2 12 2zm1 17h-2v-2h2v2zm2.07-7.75l-.9.92C13.45 12.9 13 13.5 13 15h-2v-.5c0-1.1.45-2.1 1.17-2.83l1.24-1.26c.37-.36.59-.86.59-1.41 0-1.1-.9-2-2-2s-2 .9-2 2H8c0-2.21 1.79-4 4-4s4 1.79 4 4c0 .88-.36 1.68-.93 2.25z"/></svg></n-icon>
            </div>
            <div class="chat-bubble ai typing-bubble">
              <div class="typing-dots">
                <span></span><span></span><span></span>
              </div>
            </div>
          </div>

          <n-empty v-if="aiMessages.length === 0 && !isAiTyping" description="点击下方按钮获取 AI 帮助" />
        </div>

        <!-- AI 操作按钮 -->
        <n-space :size="8">
          <n-button @click="getHint" :loading="hintLoading" :disabled="hintsRemaining <= 0 || isAiTyping" type="warning" size="small">
            获取提示 ({{ hintsRemaining }}次)
          </n-button>
          <n-button @click="analyzeCode" :loading="analyzeLoading" :disabled="isAiTyping" type="info" size="small">
            分析代码
          </n-button>
        </n-space>

        <!-- 提问输入 -->
        <n-input-group>
          <n-input
            v-model:value="aiQuestion"
            placeholder="输入你的问题..."
            @keyup.enter="askQuestion"
            :disabled="isAiTyping"
            style="flex: 1;"
          />
          <n-button type="primary" @click="askQuestion" :loading="questionLoading" :disabled="isAiTyping">
            提问
          </n-button>
        </n-input-group>
      </n-space>
    </n-modal>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, onMounted, onBeforeUnmount, nextTick, h } from 'vue'
import { useRoute } from 'vue-router'
import { useMessage } from 'naive-ui'
import { NButton, NTag } from 'naive-ui'
import * as monaco from 'monaco-editor'
import { marked } from 'marked'
import { taskApi, submissionApi, aiApi, authApi } from '@/api'

// 配置 marked
marked.setOptions({ breaks: true, gfm: true } as any)

const route = useRoute()
const message = useMessage()

const loading = ref(false)
const submitting = ref(false)
const hintLoading = ref(false)
const analyzeLoading = ref(false)
const questionLoading = ref(false)
const showAiModal = ref(false)
const aiChatEnabled = ref(true)
const isMobile = ref(window.innerWidth <= 768)

const task = ref<any>({})
const isOverdue = computed(() => !!task.value.due_at && Date.now() > new Date(`${task.value.due_at}${/[Z+]|-\d{2}:\d{2}$/.test(task.value.due_at) ? '' : 'Z'}`).getTime())
const submissionClosed = computed(() => isOverdue.value && task.value.allow_late === false)
function formatDueAt(value: string) {
  return new Date(`${value}${/[Z+]|-\d{2}:\d{2}$/.test(value) ? '' : 'Z'}`).toLocaleString()
}
const steps = ref<any[]>([])
const currentStep = ref(1)
const currentStepData = ref<any>(null)
const stepStatus = ref<'process' | 'finish' | 'error'>('process')

const editorContainer = ref<HTMLElement | null>(null)
let editor: monaco.editor.IStandaloneCodeEditor | null = null

const aiMessages = ref<{ role: string; content: string }[]>([])
const aiQuestion = ref('')
const hintsRemaining = ref(3)
const chatArea = ref<HTMLElement | null>(null)
const isAiTyping = ref(false)
let pollTimer: ReturnType<typeof setInterval> | null = null

const submissions = ref<any[]>([])
const rescoringId = ref<number | null>(null)

function handleResize() {
  isMobile.value = window.innerWidth <= 768
}

// 根据任务分类获取编辑器语言
function getEditorLanguage(category: string): string {
  const langMap: Record<string, string> = {
    'Python': 'python',
    'Web': 'html',
    'YOLO': 'python',
    '数据分析': 'python',
    '机器学习': 'python'
  }
  return langMap[category] || 'python'
}

const submissionColumns = [
  { title: '提交时间', key: 'submitted_at', render: (row: any) => new Date(row.submitted_at).toLocaleString() },
  {
    title: '状态', key: 'status', width: 100,
    render: (row: any) => {
      const map: Record<string, { label: string; type: string }> = {
        pending: { label: '待评分', type: 'warning' },
        ai_scored: { label: 'AI 已评分', type: 'success' },
        score_failed: { label: '待重评', type: 'error' },
        reviewed: { label: '已审核', type: 'info' }
      }
      const info = map[row.status] || { label: row.status, type: 'default' }
      return h(NTag, { type: info.type as any, size: 'small' }, { default: () => info.label })
    }
  },
  { title: 'AI评分', key: 'ai_score', width: 80, render: (row: any) => row.ai_score != null ? `${row.ai_score}分` : '-' },
  { title: '老师评分', key: 'teacher_score', width: 90, render: (row: any) => row.teacher_score != null ? `${row.teacher_score}分` : '-' },
  { title: '迟交扣分', key: 'late_penalty', width: 90, render: (row: any) => row.is_late ? `${row.late_penalty}%` : '-' },
  { title: '最终分数', key: 'final_score', width: 90, render: (row: any) => row.final_score != null ? `${row.final_score}分` : '-' },
  {
    title: '操作', key: 'actions', width: 90,
    render: (row: any) => row.status === 'score_failed'
      ? h(NButton, { size: 'small', loading: rescoringId.value === row.id, onClick: () => rescoreSubmission(row.id) }, { default: () => '重新评分' })
      : null
  }
]

function getCategoryType(category: string) {
  const types: Record<string, string> = { 'Python': 'info', 'Web': 'success', 'YOLO': 'warning' }
  return types[category] as any || 'info'
}

function getDifficultyType(difficulty: number) {
  if (difficulty <= 2) return 'success'
  if (difficulty <= 3) return 'warning'
  return 'error'
}

function initEditor() {
  if (!editorContainer.value) return
  const language = getEditorLanguage(task.value.category)
  editor = monaco.editor.create(editorContainer.value, {
    value: '# 在这里编写你的代码\n\n',
    language: language,
    theme: 'vs-dark',
    minimap: { enabled: false },
    fontSize: 14,
    lineNumbers: 'on',
    roundedSelection: true,
    scrollBeyondLastLine: false,
    automaticLayout: true
  })
}

function selectStep(step: any) {
  currentStep.value = step.step_order
  currentStepData.value = step
  loadSubmissions()
}

function resetCode() {
  if (editor) editor.setValue('# 在这里编写你的代码\n\n')
}

function openAiChat() {
  showAiModal.value = true
  nextTick(() => {
    if (chatArea.value) chatArea.value.scrollTop = chatArea.value.scrollHeight
  })
}

function scrollChat() {
  nextTick(() => {
    if (chatArea.value) chatArea.value.scrollTop = chatArea.value.scrollHeight
  })
}

async function submitCode() {
  if (!editor || !currentStepData.value) return
  const code = editor.getValue()
  if (!code.trim()) {
    message.warning('请先编写代码')
    return
  }
  submitting.value = true
  try {
    await submissionApi.create({
      task_id: task.value.id,
      step_id: currentStepData.value.id,
      code: code,
      language: getEditorLanguage(task.value.category)
    })
    message.success('代码提交成功，AI 正在自动评分...')
    // 轮询等待评分完成，最多 30 秒
    startPolling()
  } catch (error: any) {
    message.error(error.detail || '提交失败')
  } finally {
    submitting.value = false
  }
}

function startPolling() {
  let attempts = 0
  const maxAttempts = 15
  if (pollTimer) clearInterval(pollTimer)
  pollTimer = setInterval(async () => {
    attempts++
    await loadSubmissions()
    const latest = submissions.value[0]
    if ((latest && latest.status !== 'pending') || attempts >= maxAttempts) {
      if (pollTimer) {
        clearInterval(pollTimer)
        pollTimer = null
      }
      if (latest?.status === 'score_failed') {
        message.error('AI 评分失败，请重新提交或联系教师')
      } else if (latest && latest.status !== 'pending') {
        message.success('AI 评分完成')
      }
    }
  }, 2000)
}

async function rescoreSubmission(id: number) {
  rescoringId.value = id
  try {
    await submissionApi.rescore(id)
    message.success('重新评分完成')
    await loadSubmissions()
  } catch (error: any) {
    message.error(error?.response?.data?.detail || error?.detail || '重新评分失败，请稍后重试')
    await loadSubmissions()
  } finally {
    rescoringId.value = null
  }
}

function renderMarkdown(content: string): string {
  try {
    return marked.parse(content || '') as string
  } catch {
    return content
  }
}

async function getHint() {
  if (!currentStepData.value) return
  hintLoading.value = true
  isAiTyping.value = true
  scrollChat()
  try {
    const result = await aiApi.getHint({
      task_id: task.value.id,
      step_id: currentStepData.value.id,
      student_code: editor?.getValue()
    }) as any
    aiMessages.value.push({ role: 'ai', content: `**提示 - 级别${result.hint_level}**\n\n${result.content}` })
    hintsRemaining.value = result.remaining_hints
  } catch (error: any) {
    message.error(error.detail || '获取提示失败')
  } finally {
    hintLoading.value = false
    isAiTyping.value = false
    scrollChat()
  }
}

async function analyzeCode() {
  if (!editor || !currentStepData.value) return
  const code = editor.getValue()
  if (!code.trim()) {
    message.warning('请先编写代码')
    return
  }
  analyzeLoading.value = true
  isAiTyping.value = true
  scrollChat()
  try {
    const result = await aiApi.analyzeCode({
      task_id: task.value.id,
      step_id: currentStepData.value.id,
      code: code
    }) as any
    aiMessages.value.push({ role: 'ai', content: `**代码分析**\n\n${result.analysis}` })
  } catch (error: any) {
    message.error(error.detail || '分析失败')
  } finally {
    analyzeLoading.value = false
    isAiTyping.value = false
    scrollChat()
  }
}

async function askQuestion() {
  if (!aiQuestion.value.trim() || !currentStepData.value) return
  const q = aiQuestion.value
  aiMessages.value.push({ role: 'user', content: q })
  aiQuestion.value = ''
  questionLoading.value = true
  isAiTyping.value = true
  scrollChat()
  try {
    const result = await aiApi.getHint({
      task_id: task.value.id,
      step_id: currentStepData.value.id,
      student_code: editor?.getValue(),
      question: q
    }) as any
    aiMessages.value.push({ role: 'ai', content: result.content })
    hintsRemaining.value = result.remaining_hints
  } catch (error: any) {
    message.error(error.detail || '提问失败')
  } finally {
    questionLoading.value = false
    isAiTyping.value = false
    scrollChat()
  }
}

async function loadTask() {
  const taskId = Number(route.params.id)
  if (!taskId) return
  loading.value = true
  try {
    const taskData = await taskApi.getDetail(taskId) as any
    task.value = taskData
    steps.value = taskData.steps || []
    if (steps.value.length > 0) selectStep(steps.value[0])
  } catch (error) {
    console.error('加载任务失败', error)
  } finally {
    loading.value = false
  }
}

async function loadSubmissions() {
  try {
    const data = await submissionApi.getList({ task_id: task.value.id, step_id: currentStepData.value?.id }) as any
    submissions.value = data
  } catch (error) {
    console.error('加载提交记录失败', error)
  }
}

async function loadSettings() {
  try {
    const data = await authApi.getSettings() as any
    aiChatEnabled.value = data.ai_chat_enabled !== false
  } catch {
    aiChatEnabled.value = true
  }
}

onMounted(async () => {
  window.addEventListener('resize', handleResize)
  await loadTask()
  initEditor()
  loadSettings()
})

onBeforeUnmount(() => {
  window.removeEventListener('resize', handleResize)
  // 清理编辑器资源
  if (editor) {
    editor.dispose()
    editor = null
  }
  // 清理轮询定时器
  if (pollTimer) {
    clearInterval(pollTimer)
    pollTimer = null
  }
})
</script>

<style scoped>
.task-detail-container {
  max-width: 1400px;
  margin: 0 auto;
}

.task-header-content {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 16px;
}

.detail-layout {
  display: grid;
  grid-template-columns: 240px 1fr;
  gap: 16px;
}

.editor-actions {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-top: 16px;
  flex-wrap: wrap;
  gap: 8px;
}

.ai-chat-area {
  max-height: 480px;
  overflow-y: auto;
  padding: 20px;
  background: var(--c-sunken);
  border-radius: 12px;
}

.chat-msg {
  display: flex;
  gap: 10px;
  margin-bottom: 16px;
}

.chat-msg.user {
  flex-direction: row-reverse;
}

.chat-avatar {
  width: 32px;
  height: 32px;
  border-radius: 50%;
  display: flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}

.chat-msg.ai .chat-avatar {
  background: var(--indigo-bg);
}

.chat-msg.user .chat-avatar {
  background: var(--indigo);
}

.chat-bubble {
  max-width: 78%;
  padding: 12px 16px;
  border-radius: 12px;
  font-size: 14px;
  line-height: 1.6;
}

.chat-bubble.ai {
  background: var(--c-card);
  border: 1px solid var(--line);
  border-top-left-radius: 4px;
  color: var(--t1);
}

.chat-bubble.user {
  background: var(--indigo);
  color: white;
  border-top-right-radius: 4px;
}

/* Markdown 样式 */
.markdown-body :deep(p) {
  margin: 0 0 8px;
}

.markdown-body :deep(p:last-child) {
  margin-bottom: 0;
}

.markdown-body :deep(code) {
  background: var(--c-sunken);
  padding: 2px 6px;
  border-radius: 4px;
  font-size: 13px;
  font-family: 'Consolas', 'Monaco', monospace;
}

.markdown-body :deep(pre) {
  background: #1e1e2d;
  color: #e0e0e0;
  padding: 12px 16px;
  border-radius: 8px;
  overflow-x: auto;
  margin: 8px 0;
}

.markdown-body :deep(pre code) {
  background: none;
  padding: 0;
  color: inherit;
}

.markdown-body :deep(ul), .markdown-body :deep(ol) {
  padding-left: 20px;
  margin: 4px 0;
}

.markdown-body :deep(li) {
  margin: 2px 0;
}

.markdown-body :deep(strong) {
  font-weight: 600;
}

.markdown-body :deep(blockquote) {
  border-left: 3px solid var(--indigo);
  padding-left: 12px;
  margin: 8px 0;
  color: var(--t2);
}

/* 加载动画 */
.typing-bubble {
  padding: 14px 20px !important;
}

.typing-dots {
  display: flex;
  gap: 6px;
  align-items: center;
}

.typing-dots span {
  width: 8px;
  height: 8px;
  background: var(--indigo);
  border-radius: 50%;
  animation: bounce 1.4s infinite ease-in-out;
}

.typing-dots span:nth-child(1) { animation-delay: 0s; }
.typing-dots span:nth-child(2) { animation-delay: 0.2s; }
.typing-dots span:nth-child(3) { animation-delay: 0.4s; }

@keyframes bounce {
  0%, 80%, 100% { transform: scale(0.6); opacity: 0.4; }
  40% { transform: scale(1); opacity: 1; }
}

/* 移动端适配 */
@media (max-width: 768px) {
  .detail-layout {
    grid-template-columns: 1fr;
  }

  .task-header-content {
    flex-direction: column;
  }

  .ai-chat-area {
    max-height: 300px;
    padding: 12px;
  }

  .chat-bubble {
    max-width: 85%;
    padding: 10px 12px;
    font-size: 13px;
  }
}
</style>
