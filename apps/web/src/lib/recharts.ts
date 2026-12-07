/**
 * Recharts 的集中导出出口：仅被按需懒加载的图表模块（MetricChart、ContextEvalBoard）引用。
 * 把图表库收敛到一个共享出口，Rollup 自然将其拆为独立异步 chunk（入口 / 非图表分支都不引用）。
 */
export {
  Bar,
  BarChart,
  CartesianGrid,
  Legend,
  Line,
  LineChart,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
