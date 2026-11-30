import React from 'react';
import { Shield } from 'lucide-react';

export const AboutView: React.FC = () => {
  return (
    <div className="pb-16 font-sans">
      <section className="py-14 bg-gray-50 border-b border-gray-200">
        <div className="max-w-4xl mx-auto px-4 sm:px-6 lg:px-8 space-y-4">
          <div className="inline-flex items-center gap-2 text-xs font-mono uppercase tracking-widest text-brand-accent font-bold">
            <Shield className="w-4 h-4" />
            <span>SỨ MỆNH &amp; TƯ TƯỞNG THIẾT KẾ</span>
          </div>
          <h1 className="font-serif text-3xl sm:text-5xl font-bold text-brand-dark">
            Lá Chắn Nhận Thức &amp; Sức Đề Kháng Dân Sinh
          </h1>
        </div>
      </section>

      <section className="max-w-4xl mx-auto px-4 sm:px-6 lg:px-8 py-10 space-y-6 text-sm sm:text-base text-gray-700 leading-relaxed">
        <blockquote className="text-base sm:text-lg font-sans text-gray-900 border-l-4 border-brand-accent pl-4 py-2 italic bg-brand-subtle">
          &ldquo;Trong các cuộc khủng hoảng kinh tế bất đối xứng, những người gánh chịu tổn thất đầu tiên và nặng nề
          nhất luôn là những hộ gia đình có thu nhập trung bình và thấp—những người không có sẵn các công cụ phân
          tích vĩ mô của giới tinh hoa tài chính.&rdquo;
        </blockquote>

        <div className="space-y-2">
          <h2 className="font-serif text-xl font-bold text-brand-dark pt-2">
            Nguồn Cảm Hứng Từ Irregular Warfare Initiative (IWI)
          </h2>
          <p>
            OSINTViet kế thừa tinh thần học thuật, tính nghiêm cẩn phương pháp luận và chuẩn mực trực quan của{' '}
            <strong>Irregular Warfare Initiative (IWI)</strong>, áp dụng tư duy phân tích tình báo nguồn mở vào
            kinh tế dân sinh để nhận diện sớm các cú sốc giá cả, lãi suất và chuỗi cung ứng.
          </p>
        </div>

        <div className="space-y-2">
          <h2 className="font-serif text-xl font-bold text-brand-dark pt-2">
            Nguyên Tắc &ldquo;Vỏ Tiếng Anh, Ruột Tiếng Việt&rdquo;
          </h2>
          <p>
            Hạ tầng mã nguồn, tên biến, API route và schema dữ liệu tuân thủ chuẩn tiếng Anh (English snake_case),
            trong khi toàn bộ giải thích, luận điểm vĩ mô và khuyến nghị hộ gia đình được trình bày bằng tiếng Việt
            rõ ràng, không bịa đặt số liệu khi thiếu dữ liệu đầu vào.
          </p>
        </div>
      </section>
    </div>
  );
};
