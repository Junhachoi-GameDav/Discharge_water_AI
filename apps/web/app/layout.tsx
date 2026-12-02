import type { Metadata } from 'next';
import './globals.css';
export const metadata: Metadata = {title:'방류량 모니터링 시스템',description:'저수위, 강우량, 방류량 예측모델 통합 대시보드'};
export default function RootLayout({children}:{children:React.ReactNode}) { return <html lang="ko"><body>{children}</body></html>; }
