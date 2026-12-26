import { DefaultCards } from "@agentscope-ai/chat";
import { AudioDownload } from "./AudioDownload";
import styles from "./index.module.less";

export { AudioDownload };

interface AudioData {
  name?: string;
  src: string;
}

export function DownloadableAudios({ data }: { data: AudioData[] }) {
  return (
    <div className={styles.mediaList}>
      {data.map((audio, index) => (
        <AudioDownload
          key={`${audio.src}-${index}`}
          url={audio.src}
          filename={audio.name}
        >
          <DefaultCards.Audios data={[audio]} />
        </AudioDownload>
      ))}
    </div>
  );
}
