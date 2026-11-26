interface BrandLogoProps {
  className?: string;
  alt?: string;
}

/** The shared product mark; keep its colors and proportions from logo.svg. */
export default function BrandLogo({ className = "", alt = "ElectroShorts" }: BrandLogoProps) {
  return (
    <img
      src={`${import.meta.env.BASE_URL}logo.svg`}
      alt={alt}
      width={512}
      height={512}
      draggable={false}
      className={`pointer-events-none block shrink-0 select-none object-contain ${className}`}
    />
  );
}
