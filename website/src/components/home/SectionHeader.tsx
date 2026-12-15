import type {ReactNode} from 'react';
import styles from './home.module.css';

interface SectionHeaderProps {
  index: string;
  eyebrow: string;
  id: string;
  title: ReactNode;
  children?: ReactNode;
}

export default function SectionHeader({index, eyebrow, id, title, children}: SectionHeaderProps): ReactNode {
  return (
    <div className={styles.sectionHeader}>
      <p className={styles.eyebrow}>
        <span>{index}</span> {eyebrow}
      </p>
      <h2 id={id} className={styles.title}>
        {title}
      </h2>
      {children && <div className={styles.lede}>{children}</div>}
    </div>
  );
}
