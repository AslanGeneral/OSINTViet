import React, { useState } from 'react';
import { PipelineOutput } from '../../types';
import { useLanguage } from '../../context/LanguageContext';
import {
  FileCode,
  FileText,
  ShieldCheck,
  Copy,
  Check,
  Layers,
  AlertTriangle,
  CircleSlash,
  ListChecks,
} from 'lucide-react';

interface OutputViewerProps {
  output: PipelineOutput | null;
  loading: boolean;
  error?: string | null;
}

const statusClasses: Record<string, string> = {
  ok: 'bg-emerald-950/60 border-emerald-800 text-emerald-300',
  ok_with_warnings: 'bg-amber-950/60 border-amber-800 text-amber-300',
  failed: 'bg-red-950/60 border-red-800 text-red-300',
};

export const OutputViewer: React.FC<OutputViewerProps> = ({ output, loading, error }) => {
  const { language } = useLanguage();
  const [activeTab, setActiveTab] = useState<'report' | 'budget' | 'audit' | 'raw'>('report');
  const [copied, setCopied] = useState(false);

  const handleCopy = () => {
    if (!output) return;
    const textToCopy =
      activeTab === 'raw'
        ? JSON.stringify(output, null, 2)
        : activeTab === 'budget'
        ? JSON.stringify(output.micro ?? null, null, 2)
        : activeTab === 'audit'
        ? JSON.stringify(output.validation ?? null, null, 2)
        : output.macro?.summary || '';
    navigator.clipboard.writeText(textToCopy);
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  };

  if (loading) {
    return (
      <div className="flex-1 bg-[#1e1e1e] text-gray-300 flex flex-col items-center justify-center p-8 font-mono">
        <div className="w-12 h-12 border-2 border-brand-accent border-t-transparent rounded-full animate-spin mb-4"></div>
        <div className="text-sm font-bold text-gray-200">Đang thực thi Pipeline V2...</div>
        <div className="text-xs text-gray-500 mt-2">
          S1 Input → S2 Classifier → S3 Cache Log → S4 Econ-Engine → S5 Revalidation → S7 Output
        </div>
      </div>
    );
  }

  const failure = error || (output?.status === 'failed' ? output.error?.message : null);

  if (!output) {
    return (
      <div className="flex-1 bg-[#1e1e1e] text-gray-400 flex flex-col items-center justify-center p-8 font-mono text-center">
        <div className="w-16 h-16 bg-[#252526] rounded-full flex items-center justify-center mb-4 border border-[#3c3c3c]">
          {failure ? (
            <AlertTriangle className="w-8 h-8 text-red-400" />
          ) : (
            <FileCode className="w-8 h-8 text-gray-500" />
          )}
        </div>
        <h3 className={`text-sm font-bold mb-1 ${failure ? 'text-red-300' : 'text-gray-300'}`}>
          {failure
            ? language === 'vi'
              ? 'Pipeline thất bại'
              : 'Pipeline failed'
            : language === 'vi'
            ? 'Chưa có dữ liệu phân tích'
            : 'No Analysis Output Yet'}
        </h3>
        <p className="text-xs text-gray-500 max-w-md">
          {failure
            ? failure
            : language === 'vi'
            ? 'Nhập câu hỏi hoặc bối cảnh cá nhân vào khung bên trái và bấm "Chạy Phân Tích Pipeline V2" để xem kết quả trình bày tại đây.'
            : 'Enter questions or personal context in the left panel and click "Run Pipeline V2 Analysis" to render results here.'}
        </p>
      </div>
    );
  }

  const validation = output.validation;
  const failedChecks = validation?.checks.filter((check) => !check.passed) ?? [];

  return (
    <div className="flex-1 bg-[#1e1e1e] text-gray-200 flex flex-col h-full overflow-hidden font-sans">
      {/* Editor Tabs Bar */}
      <div className="flex items-center justify-between bg-[#252526] border-b border-[#3c3c3c] px-2 shrink-0 overflow-x-auto">
        <div className="flex items-center space-x-1">
          <button
            onClick={() => setActiveTab('report')}
            className={`px-3 py-2 text-xs font-mono flex items-center gap-1.5 border-t-2 transition-all ${
              activeTab === 'report'
                ? 'bg-[#1e1e1e] text-white border-brand-accent font-bold'
                : 'text-gray-400 border-transparent hover:bg-[#2a2d2e] hover:text-gray-200'
            }`}
          >
            <FileText className="w-3.5 h-3.5 text-blue-400" />
            <span>analysis_report.md</span>
          </button>

          <button
            onClick={() => setActiveTab('budget')}
            className={`px-3 py-2 text-xs font-mono flex items-center gap-1.5 border-t-2 transition-all ${
              activeTab === 'budget'
                ? 'bg-[#1e1e1e] text-white border-brand-accent font-bold'
                : 'text-gray-400 border-transparent hover:bg-[#2a2d2e] hover:text-gray-200'
            }`}
          >
            <FileCode className="w-3.5 h-3.5 text-emerald-400" />
            <span>household_budget.json</span>
          </button>

          <button
            onClick={() => setActiveTab('audit')}
            className={`px-3 py-2 text-xs font-mono flex items-center gap-1.5 border-t-2 transition-all ${
              activeTab === 'audit'
                ? 'bg-[#1e1e1e] text-white border-brand-accent font-bold'
                : 'text-gray-400 border-transparent hover:bg-[#2a2d2e] hover:text-gray-200'
            }`}
          >
            <ShieldCheck className="w-3.5 h-3.5 text-purple-400" />
            <span>revalidation_audit.log</span>
          </button>

          <button
            onClick={() => setActiveTab('raw')}
            className={`px-3 py-2 text-xs font-mono flex items-center gap-1.5 border-t-2 transition-all ${
              activeTab === 'raw'
                ? 'bg-[#1e1e1e] text-white border-brand-accent font-bold'
                : 'text-gray-400 border-transparent hover:bg-[#2a2d2e] hover:text-gray-200'
            }`}
          >
            <Layers className="w-3.5 h-3.5 text-amber-400" />
            <span>pipeline_output.json</span>
          </button>
        </div>

        <div className="flex items-center space-x-2 px-2">
          <button
            onClick={handleCopy}
            className="p-1 text-gray-400 hover:text-white rounded hover:bg-[#333333] transition-colors"
            title="Sao chép nội dung"
          >
            {copied ? <Check className="w-3.5 h-3.5 text-emerald-400" /> : <Copy className="w-3.5 h-3.5" />}
          </button>
        </div>
      </div>

      {/* Editor Content Body */}
      <div className="flex-1 overflow-y-auto p-6 space-y-6">
        {failure && (
          <div className="max-w-4xl mx-auto p-4 bg-red-950/60 border border-red-800 text-red-200 rounded font-mono text-xs space-y-1">
            <div className="flex items-center gap-2 font-bold uppercase tracking-wider">
              <AlertTriangle className="w-4 h-4 text-red-400" />
              <span>Pipeline failure</span>
            </div>
            <div>{failure}</div>
            {output.error && (
              <>
                <div className="text-red-300">Code: {output.error.code}</div>
                <div className="text-red-300">Suggestion: {output.error.suggestion}</div>
              </>
            )}
          </div>
        )}

        {/* TAB 1: Markdown Report */}
        {activeTab === 'report' && (
          <div className="max-w-4xl mx-auto space-y-6">
            {/* Top Status Header */}
            <div className="p-4 bg-[#252526] border border-[#3c3c3c] rounded flex flex-col sm:flex-row sm:items-center justify-between gap-3">
              <div>
                <div className="flex items-center space-x-2 font-mono text-[11px] text-gray-400 mb-1">
                  <span className="text-emerald-400 font-bold">● S7_PIPELINE_OUTPUT</span>
                  <span>•</span>
                  <span>Run ID: {output.run_id}</span>
                  <span>•</span>
                  <span className="uppercase text-purple-400 font-bold">Mode: {output.mode_used}</span>
                </div>
                <h2 className="font-serif text-xl sm:text-2xl font-bold text-white">
                  Báo Cáo Phân Tích Định Lượng &amp; Tác Động Vi Mô
                </h2>
              </div>

              <div
                className={`shrink-0 flex items-center gap-2 px-3 py-1.5 rounded font-mono text-xs border ${
                  statusClasses[output.status] || statusClasses.failed
                }`}
              >
                <ShieldCheck className="w-4 h-4" />
                <span>{output.status}</span>
              </div>
            </div>

            {/* Run metadata */}
            <div className="grid grid-cols-1 sm:grid-cols-3 gap-3 font-mono text-xs">
              <div className="bg-[#252526] border border-[#3c3c3c] p-3 rounded">
                <div className="text-[10px] text-gray-400 uppercase">Classifier</div>
                <div className="text-white font-bold mt-1">
                  {output.classifier
                    ? `${output.classifier.label} (${(output.classifier.confidence * 100).toFixed(1)}%)`
                    : 'Không có'}
                </div>
              </div>
              <div className="bg-[#252526] border border-[#3c3c3c] p-3 rounded">
                <div className="text-[10px] text-gray-400 uppercase">Validation</div>
                <div className={`font-bold mt-1 ${validation?.passed ? 'text-emerald-400' : 'text-red-400'}`}>
                  {validation ? (validation.passed ? 'Đạt' : `Không đạt (${failedChecks.length} lỗi)`) : 'Không có'}
                </div>
              </div>
              <div className="bg-[#252526] border border-[#3c3c3c] p-3 rounded">
                <div className="text-[10px] text-gray-400 uppercase">Warnings</div>
                <div className="text-white font-bold mt-1">{output.warnings.length}</div>
              </div>
            </div>

            {/* Macro Result */}
            <div className="p-4 bg-[#252526] border border-[#3c3c3c] rounded space-y-2">
              <h4 className="font-mono text-xs uppercase tracking-wider text-brand-accent font-bold">
                I. KẾT QUẢ VĨ MÔ (MACRO RESULT)
              </h4>
              {output.macro ? (
                <>
                  <p className="font-serif text-sm text-gray-200 leading-relaxed">{output.macro.summary}</p>
                  {output.macro.claims.length > 0 && (
                    <div className="pt-2 border-t border-[#333333] space-y-1.5 font-mono text-xs">
                      {output.macro.claims.map((claim, index) => (
                        <div key={index} className="text-gray-300">
                          • <span className="text-gray-100">{claim.text}</span>{' '}
                          <span className="text-gray-500 text-[10px]">
                            [{claim.support.length > 0 ? claim.support.join(', ') : 'không có nguồn'}]
                          </span>
                        </div>
                      ))}
                    </div>
                  )}
                </>
              ) : (
                <p className="text-xs text-gray-500 font-mono">Không có kết quả vĩ mô trong lần chạy này.</p>
              )}
            </div>

            {/* Micro Transmission Chains */}
            <div className="p-4 bg-[#252526] border border-[#3c3c3c] rounded space-y-3">
              <div className="flex items-center justify-between">
                <h4 className="font-mono text-xs uppercase tracking-wider text-emerald-400 font-bold">
                  II. KÊNH TRUYỀN DẪN VI MÔ HỘ GIA ĐÌNH (MICRO CHAINS)
                </h4>
                {output.micro && (
                  <span className="text-[10px] font-mono text-gray-500">
                    upstream_macro_used={String(output.micro.upstream_macro_used)}
                  </span>
                )}
              </div>

              {output.micro && output.micro.transmission_chains.length > 0 ? (
                <div className="space-y-3">
                  {output.micro.transmission_chains.map((chain, index) => (
                    <div key={index} className="p-3 bg-[#1e1e1e] rounded border border-[#333333] space-y-1.5">
                      <div className="flex flex-wrap items-center gap-2 font-mono text-xs">
                        <span className="font-bold text-white">{chain.channel}</span>
                        <span
                          className={`px-1.5 py-0.5 rounded text-[10px] font-bold ${
                            chain.direction === 'negative'
                              ? 'bg-red-950 text-red-300'
                              : chain.direction === 'positive'
                              ? 'bg-emerald-950 text-emerald-300'
                              : 'bg-gray-800 text-gray-300'
                          }`}
                        >
                          {chain.direction}
                        </span>
                        <span className="px-1.5 py-0.5 rounded text-[10px] bg-[#2d2d30] text-gray-300">
                          {chain.magnitude_status}
                        </span>
                      </div>
                      <p className="text-xs text-gray-300 leading-relaxed">{chain.mechanism}</p>
                      {chain.magnitude_value && (
                        <p className="text-[11px] font-mono text-emerald-300">{chain.magnitude_value}</p>
                      )}
                      {chain.source_or_formula && (
                        <p className="text-[10px] font-mono text-gray-500">
                          Nguồn/công thức: {chain.source_or_formula}
                        </p>
                      )}
                    </div>
                  ))}
                </div>
              ) : (
                <p className="text-xs text-gray-500 font-mono">Không có kênh truyền dẫn vi mô trong lần chạy này.</p>
              )}

              {output.micro && output.micro.assumptions.length > 0 && (
                <div className="pt-2 border-t border-[#333333] space-y-1 font-mono text-[11px] text-gray-400">
                  <div className="font-bold text-gray-300 uppercase">Giả định</div>
                  {output.micro.assumptions.map((item, index) => (
                    <div key={index}>- {item}</div>
                  ))}
                </div>
              )}

              {output.micro && output.micro.what_would_change_this.length > 0 && (
                <div className="pt-2 border-t border-[#333333] space-y-1 font-mono text-[11px] text-gray-400">
                  <div className="font-bold text-gray-300 uppercase">Điều gì sẽ thay đổi kết luận</div>
                  {output.micro.what_would_change_this.map((item, index) => (
                    <div key={index}>- {item}</div>
                  ))}
                </div>
              )}
            </div>

            {/* Warnings */}
            {output.warnings.length > 0 && (
              <div className="p-3 bg-amber-950/40 border border-amber-900 rounded font-mono text-xs text-amber-200 space-y-1">
                <div className="flex items-center gap-2 font-bold uppercase tracking-wider">
                  <AlertTriangle className="w-4 h-4" />
                  <span>Cảnh báo ({output.warnings.length})</span>
                </div>
                {output.warnings.map((warning, index) => (
                  <div key={index}>- {warning}</div>
                ))}
              </div>
            )}

            {/* Validation Summary */}
            <div className="p-4 bg-[#252526] border border-[#3c3c3c] rounded space-y-2">
              <h4 className="font-mono text-xs uppercase tracking-wider text-purple-400 font-bold">
                III. KIỂM CHỨNG S5 (REVALIDATION)
              </h4>
              {validation && validation.checks.length > 0 ? (
                <div className="space-y-1.5 font-mono text-xs">
                  {validation.checks.map((check, index) => (
                    <div key={index} className="flex flex-wrap items-center gap-2">
                      {check.passed ? (
                        <ShieldCheck className="w-3.5 h-3.5 text-emerald-400" />
                      ) : (
                        <CircleSlash className="w-3.5 h-3.5 text-red-400" />
                      )}
                      <span className={check.passed ? 'text-emerald-300' : 'text-red-300'}>
                        [{check.passed ? 'PASS' : 'FAIL'}] {check.name}
                      </span>
                      {check.method && <span className="text-gray-500 text-[10px]">({check.method})</span>}
                      {check.failed_items.length > 0 && (
                        <span className="text-red-300 text-[10px]">
                          {check.failed_items.join('; ')}
                        </span>
                      )}
                    </div>
                  ))}
                </div>
              ) : (
                <p className="text-xs text-gray-500 font-mono">Không có báo cáo kiểm chứng.</p>
              )}
              {validation?.purge && (
                <div className="pt-2 border-t border-[#333333] font-mono text-[11px] text-gray-400">
                  Purge: {validation.purge.outcome} · removed={validation.purge.entries_removed} ·
                  dry_run={String(validation.purge.dry_run)}
                </div>
              )}
            </div>

            {/* Artifacts */}
            {Object.keys(output.artifacts).length > 0 && (
              <div className="p-4 bg-[#252526] border border-[#3c3c3c] rounded space-y-1 font-mono text-[11px] text-gray-400">
                <div className="flex items-center gap-2 text-gray-300 font-bold uppercase">
                  <ListChecks className="w-3.5 h-3.5" />
                  <span>Artifacts</span>
                </div>
                {Object.entries(output.artifacts).map(([name, path]) => (
                  <div key={name} className="truncate">
                    <span className="text-gray-300">{name}</span>: {path}
                  </div>
                ))}
              </div>
            )}

            <div className="text-[10px] font-mono text-gray-500 flex flex-wrap justify-between gap-2 border-t border-[#333333] pt-2">
              <span>Bắt đầu: {new Date(output.started_at).toLocaleString()}</span>
              <span>
                Kết thúc: {output.finished_at ? new Date(output.finished_at).toLocaleString() : 'chưa ghi nhận'}
              </span>
            </div>
          </div>
        )}

        {/* TAB 2: Household Budget JSON */}
        {activeTab === 'budget' && (
          <div className="bg-[#181818] p-4 rounded border border-[#333333] font-mono text-xs text-gray-300 overflow-x-auto">
            <pre>{JSON.stringify(output.micro ?? null, null, 2)}</pre>
          </div>
        )}

        {/* TAB 3: Revalidation Audit Log */}
        {activeTab === 'audit' && (
          <div className="bg-[#181818] p-4 rounded border border-[#333333] font-mono text-xs space-y-2 text-gray-300">
            <div className="text-emerald-400 font-bold">=== S5 REVALIDATION &amp; PURGE AUDIT LOG ===</div>
            {validation ? (
              <>
                <div className={validation.passed ? 'text-emerald-400' : 'text-red-400'}>
                  Overall: {validation.passed ? 'PASS' : 'FAIL'}
                </div>
                {validation.checks.map((check, index) => (
                  <div key={index} className="space-y-0.5">
                    <div className={check.passed ? 'text-gray-200' : 'text-red-300'}>
                      [{check.passed ? 'PASS' : 'FAIL'}] {check.name}
                      {check.method ? ` · ${check.method}` : ''}
                    </div>
                    {check.failed_items.map((item, itemIndex) => (
                      <div key={itemIndex} className="text-red-400 pl-4">
                        - {item}
                      </div>
                    ))}
                  </div>
                ))}
                {validation.warnings.map((warning, index) => (
                  <div key={index} className="text-amber-300">
                    [WARN] {warning}
                  </div>
                ))}
                {validation.purge ? (
                  <div className="text-purple-300 pt-2 border-t border-[#333333]">
                    Purge outcome: {validation.purge.outcome} · attempted={String(validation.purge.attempted)} ·
                    committed={String(validation.purge.committed)} · removed={validation.purge.entries_removed}
                  </div>
                ) : (
                  <div className="text-gray-500 pt-2 border-t border-[#333333]">Không có purge report.</div>
                )}
              </>
            ) : (
              <div className="text-gray-500">Không có validation report.</div>
            )}
            <div className="text-gray-500 pt-2 border-t border-[#333333]">
              Audit Trail ID: {output.run_id} | Started: {output.started_at}
              {' | '}Finished: {output.finished_at || 'chưa ghi nhận'}
            </div>
          </div>
        )}

        {/* TAB 4: Raw Pipeline Output JSON */}
        {activeTab === 'raw' && (
          <div className="bg-[#181818] p-4 rounded border border-[#333333] font-mono text-xs text-emerald-300 overflow-x-auto">
            <pre>{JSON.stringify(output, null, 2)}</pre>
          </div>
        )}
      </div>
    </div>
  );
};
