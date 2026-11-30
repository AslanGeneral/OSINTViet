import React from 'react';
import { Terminal, ShieldCheck, BookOpen, ArrowRight } from 'lucide-react';

interface PipelineV2GuideViewProps {
  onOpenTool: () => void;
}

export const PipelineV2GuideView: React.FC<PipelineV2GuideViewProps> = ({ onOpenTool }) => {
  return (
    <div className="pb-16 font-sans">
      <section className="py-12 bg-gray-50 border-b border-gray-200">
        <div className="max-w-4xl mx-auto px-4 sm:px-6 lg:px-8 space-y-4">
          <span className="text-xs font-mono uppercase tracking-widest text-brand-accent font-bold">
            MACRO → MICRO • PIPELINE V2 GUIDE
          </span>
          <h1 className="font-serif text-3xl sm:text-5xl font-bold text-brand-dark">
            Hướng dẫn sử dụng Pipeline V2
          </h1>
          <p className="text-gray-700 leading-relaxed text-sm sm:text-base">
            Pipeline V2 chạy một chuỗi thống nhất: nhận truy vấn và bối cảnh cá nhân, phân loại vĩ mô/vi mô,
            lưu cache theo từng lần chạy, chạy engine kinh tế, kiểm tra lại bằng embedding, purge cache đã
            kiểm chứng, rồi chuyển kết quả sang orchestrator. Mọi số liệu hoặc được tính từ đầu vào của bạn,
            hoặc được trích dẫn nguồn; nếu thiếu dữ liệu, kênh được ghi{' '}
            <code className="bg-gray-200 px-1.5 py-0.5 rounded text-xs font-mono">not_estimated</code>.
          </p>
          <div className="pt-2">
            <button
              type="button"
              onClick={onOpenTool}
              className="inline-flex items-center gap-2 px-5 py-2.5 bg-brand-accent hover:bg-brand-accent-hover text-white text-xs font-mono font-bold uppercase tracking-wider transition-colors"
            >
              <Terminal className="w-4 h-4" />
              <span>Mở VS Code Studio (Pipeline V2)</span>
              <ArrowRight className="w-4 h-4" />
            </button>
          </div>
        </div>
      </section>

      <section className="max-w-4xl mx-auto px-4 sm:px-6 lg:px-8 py-10 space-y-8 text-sm text-gray-700 leading-relaxed">
        <div className="space-y-3">
          <h2 className="font-serif text-xl font-bold text-brand-dark flex items-center gap-2">
            <BookOpen className="w-5 h-5 text-brand-accent" />
            <span>1. Chọn chế độ</span>
          </h2>
          <ul className="list-disc pl-6 space-y-2">
            <li><strong>macro</strong>: chỉ chạy engine vĩ mô SPEC-MACRO-QUANT v5.7.</li>
            <li><strong>micro</strong>: chỉ chạy engine hộ gia đình; có thể chạy độc lập khi có bối cảnh cá nhân.</li>
            <li><strong>dual</strong>: chạy vĩ mô trước, rồi truyền kết quả đã ký sang vi mô. Nếu vĩ mô lỗi, vi mô không chạy.</li>
            <li><strong>auto</strong>: dùng bộ phân loại đã hiệu chuẩn. Nếu tín hiệu là <code className="font-mono bg-gray-100 px-1">mixed</code> hoặc độ tin cậy thấp, bạn phải chọn rõ chế độ, trừ khi thêm <code className="font-mono bg-gray-100 px-1">--allow-dual</code>.</li>
          </ul>
        </div>

        <div className="space-y-3">
          <h2 className="font-serif text-xl font-bold text-brand-dark">2. Bối cảnh cá nhân &amp; Hồ sơ hộ gia đình</h2>
          <p>
            Mặc định <code className="font-mono bg-gray-100 px-1">PersonalContext</code> chỉ nằm trong bộ nhớ của lần chạy.
            Chỉ khi <code className="font-mono bg-gray-100 px-1">persist_opt_in=true</code> thì bối cảnh mới được lưu cùng cache log.
            Không bao giờ đưa API key vào tệp bối cảnh.
          </p>
          <pre className="bg-gray-900 text-gray-100 text-xs rounded p-4 overflow-x-auto font-mono"><code>{`{
  "monthly_income_million_vnd": 22.0,
  "monthly_expenditure_million_vnd": 18.0,
  "budget_shares_w0": [0.45, 0.25, 0.12, 0.18],
  "n_adults": 2,
  "n_children": 1,
  "liquid_assets_million_vnd": 18.0,
  "monthly_debt_service_million_vnd": 3.2,
  "crra_rho": 2.5
}`}</code></pre>
        </div>

        <div className="space-y-3">
          <h2 className="font-serif text-xl font-bold text-brand-dark">3. Dòng lệnh CLI</h2>
          <pre className="bg-gray-900 text-gray-100 text-xs rounded p-4 overflow-x-auto font-mono"><code>{`.venv/bin/python run_full_workflow.py --mode=dual \\
  --query "Lạm phát và lãi suất ảnh hưởng hộ gia đình tôi thế nào?" \\
  --context-file=context.json --household-file=household.json`}</code></pre>
        </div>

        <div className="p-4 bg-emerald-50 border border-emerald-200 rounded text-xs font-mono text-emerald-900 flex items-start gap-2.5">
          <ShieldCheck className="w-4 h-4 text-emerald-700 shrink-0 mt-0.5" />
          <div>
            <strong>Kiểm chứng S5 &amp; Purge:</strong> Cache log đi qua các trạng thái{' '}
            <code>written → consumed_by_engine → revalidating → verified → purged</code>.
            Bản ghi thất bại bị chuyển sang <code>quarantined</code> và pipeline trả về lỗi có cấu trúc thay vì bịa số.
          </div>
        </div>
      </section>
    </div>
  );
};
