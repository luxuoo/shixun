<template>
  <div class="task-list-container">
    <div class="page-header">
      <h2>教学任务</h2>
      <n-space>
        <n-select v-model:value="selectedCategory" :options="categoryOptions" placeholder="分类" clearable style="width: 130px;" @update:value="loadTasks" />
        <n-select v-model:value="selectedDifficulty" :options="difficultyOptions" placeholder="难度" clearable style="width: 130px;" @update:value="loadTasks" />
      </n-space>
    </div>

    <n-spin :show="loading">
      <div class="task-grid">
        <div v-for="task in tasks" :key="task.id" class="task-card" @click="router.push(`/tasks/${task.id}`)">
          <div class="task-cover" :style="{ background: coverBg(task.category) }">
            <AoraBot
              :shape="coverShape(task.category)"
              :color="coverInk(task.category)"
              face="eyes"
              :sizePx="64"
              :lineWeight="1.1"
              :seed="`cover-${task.id}`"
            />
          </div>
          <div class="task-body">
            <div class="task-tags">
              <n-tag :type="getCategoryType(task.category)" size="small" round>{{ task.category || '未分类' }}</n-tag>
              <n-tag :type="getDifficultyType(task.difficulty)" size="small">{{ task.difficulty }}星</n-tag>
            </div>
            <h3 class="task-title">{{ task.title }}</h3>
            <p class="task-desc">{{ task.description?.substring(0, 80) }}{{ task.description?.length > 80 ? '...' : '' }}</p>
            <div class="task-meta">
              <span>{{ task.estimated_hours || '? ' }}小时</span>
              <span>{{ task.total_steps }}步</span>
              <span v-if="task.due_at">截止 {{ formatDueAt(task.due_at) }}</span>
            </div>
          </div>
        </div>
      </div>
      <EmptyState v-if="!loading && tasks.length === 0" text="还没有实训任务" shape="bulb" color="" state="bored" :sizePx="72" seed="empty-tasks" />
    </n-spin>
  </div>
</template>

<script setup lang="ts">
import { ref, onMounted } from 'vue'
import { useRouter } from 'vue-router'
import { useMessage } from 'naive-ui'
import { taskApi } from '@/api'

const router = useRouter()
const message = useMessage()
const loading = ref(false)
const tasks = ref<any[]>([])
const selectedCategory = ref<string | null>(null)
const selectedDifficulty = ref<number | null>(null)

const categoryOptions = [
  { label: 'Python', value: 'Python' },
  { label: 'Web', value: 'Web' },
  { label: 'YOLO', value: 'YOLO' },
  { label: '数据分析', value: '数据分析' },
  { label: '机器学习', value: '机器学习' }
]

const difficultyOptions = [
  { label: '1星 入门', value: 1 },
  { label: '2星 基础', value: 2 },
  { label: '3星 中等', value: 3 },
  { label: '4星 进阶', value: 4 },
  { label: '5星 高级', value: 5 }
]

/* 分类视觉：淡底 + 角色，替代原来的高饱和渐变封面 */
const CATEGORY_VISUAL: Record<string, { bg: string; ink: string; shape: string }> = {
  'Python': { bg: 'var(--indigo-bg)', ink: 'blue', shape: 'circle' },
  'Web': { bg: 'var(--cyan-bg)', ink: 'cyan', shape: 'cloud' },
  'YOLO': { bg: 'var(--green-bg)', ink: 'green', shape: 'star' },
  '数据分析': { bg: 'var(--orange-bg)', ink: 'orange', shape: 'gem' },
  '机器学习': { bg: 'var(--purple-bg)', ink: 'violet', shape: 'planet' }
}

function visualOf(category: string) {
  return CATEGORY_VISUAL[category] || { bg: 'var(--c-sunken)', ink: 'black', shape: 'blob' }
}

function coverBg(category: string) {
  return visualOf(category).bg
}

function coverInk(category: string) {
  return visualOf(category).ink
}

function coverShape(category: string) {
  return visualOf(category).shape
}

function getCategoryType(category: string) {
  const t: Record<string, string> = { 'Python': 'info', 'Web': 'success', 'YOLO': 'warning' }
  return t[category] as any || 'info'
}

function getDifficultyType(d: number) {
  if (d <= 2) return 'success'
  if (d <= 3) return 'warning'
  return 'error'
}

function formatDueAt(value: string) {
  return new Date(`${value}${/[Z+]|-\d{2}:\d{2}$/.test(value) ? '' : 'Z'}`).toLocaleString()
}

async function loadTasks() {
  loading.value = true
  try {
    const data = await taskApi.getList(selectedCategory.value || undefined) as any
    tasks.value = data
  } catch (error: any) {
    message.error(error?.detail || '加载任务列表失败')
  } finally {
    loading.value = false
  }
}

onMounted(() => { loadTasks() })
</script>

<style scoped>
.task-list-container {
  max-width: 1200px;
  margin: 0 auto;
}

.page-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 24px;
  flex-wrap: wrap;
  gap: 12px;
}

.page-header h2 { margin: 0; font-size: 20px; }

.task-grid {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 16px;
}

.task-card {
  background: var(--c-card);
  border-radius: 12px;
  border: 1px solid var(--line);
  overflow: hidden;
  cursor: pointer;
  transition: transform 0.2s, box-shadow 0.2s, border-color 0.2s;
}

.task-card:hover {
  transform: translateY(-3px);
  box-shadow: var(--shadow-2);
  border-color: var(--line);
}

.task-cover {
  height: 104px;
  display: flex;
  align-items: center;
  justify-content: center;
}

.task-body {
  padding: 16px;
}

.task-tags {
  display: flex;
  gap: 8px;
  margin-bottom: 10px;
}

.task-title {
  margin: 0 0 8px;
  font-size: 16px;
  font-weight: 600;
  color: var(--t1);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.task-desc {
  margin: 0 0 12px;
  font-size: 13px;
  color: var(--t2);
  line-height: 1.5;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.task-meta {
  display: flex;
  gap: 16px;
  font-size: 12px;
  color: var(--t3);
}

/* 响应式 */
@media (max-width: 768px) {
  .task-grid {
    grid-template-columns: 1fr;
    gap: 12px;
  }

  .task-cover {
    height: 88px;
  }

  .page-header {
    flex-direction: column;
    align-items: flex-start;
  }
}

@media (min-width: 769px) and (max-width: 1024px) {
  .task-grid {
    grid-template-columns: repeat(2, 1fr);
  }
}
</style>
