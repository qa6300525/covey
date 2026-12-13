import React, { useEffect, useRef } from 'react';
import { SearchPanel } from './Search';

const SearchDialog: React.FC<{ onClose: () => void }> = ({ onClose }) => {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const dialog = ref.current!;
    dialog.showModal();
    return () => dialog.close();
  }, []);
  const close = (): void => {
    ref.current!.close();
    onClose();
  };
  return (
    <dialog
      ref={ref}
      className="search-dialog"
      aria-label="搜索"
      onCancel={(e) => { e.preventDefault(); close(); }}
      onClick={(e) => { if (e.target === e.currentTarget) close(); }}
    >
      <SearchPanel onClose={close} />
    </dialog>
  );
};

export default SearchDialog;
