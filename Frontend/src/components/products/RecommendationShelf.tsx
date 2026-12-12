import React from 'react';
import { Product, RecommendedProduct } from '../../types';
import { ProductCard } from './ProductCard';

interface RecommendationShelfProps {
  eyebrow: string;
  title: string;
  products: RecommendedProduct[];
  loading?: boolean;
  onOpenDetail: (product: Product) => void;
}

export const RecommendationShelf: React.FC<RecommendationShelfProps> = ({
  eyebrow,
  title,
  products,
  loading = false,
  onOpenDetail,
}) => {
  if (!loading && products.length === 0) {
    return null;
  }

  return (
    <section className="space-y-4 py-4">
      <div className="border-b border-softBorder dark:border-dark-border pb-3">
        <span className="text-[11px] font-semibold uppercase tracking-widest text-bronze dark:text-bronze-gold">
          {eyebrow}
        </span>
        <h3 className="font-serif text-xl sm:text-2xl font-normal text-espresso dark:text-porcelain mt-0.5">
          {title}
        </h3>
      </div>

      {loading ? (
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-5">
          {[0, 1, 2, 3].map((idx) => (
            <div
              key={idx}
              className="h-72 rounded-2xl bg-white/60 dark:bg-dark-surface/60 border border-softBorder dark:border-dark-border animate-pulse"
            />
          ))}
        </div>
      ) : (
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-5">
          {products.map((product) => (
            <ProductCard
              key={product.id}
              product={product}
              onOpenDetail={onOpenDetail}
            />
          ))}
        </div>
      )}
    </section>
  );
};
